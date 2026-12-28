# SPDX-License-Identifier: Apache-2.0
"""Camera portal grant and its scoped PipeWire device provider.

No raw hardware or unrestricted PipeWire socket permission is needed. The
provider and remote FD remain owned by this window until capture has stopped.
"""
import os
import uuid
import gi
gi.require_version('Gst', '1.0')
from gi.repository import Gio, GLib, Gst
from .camera_backend import (
    CameraDevice,
    _FP6_MOUNT_ROTATIONS,
    _effective_mount_rotation,
    _preview_saturation,
    _still_capture_profile,
    _viewfinder_profile,
)

PORTAL = 'org.freedesktop.portal.Desktop'
PATH = '/org/freedesktop/portal/desktop'
CAMERA = 'org.freedesktop.portal.Camera'


def _portal_rotation(props) -> int:
    """Read api.libcamera.rotation, tolerating string or int property values.

    PipeWire/libcamera exposes the DT rotation as a node property. Depending
    on the PipeWire version it arrives as a string ("90") or an int (90).
    Returns 0 when the property is absent or unparseable — the safe identity
    default for standard webcams.
    """
    for key in ('api.libcamera.rotation', 'api.libcamera.Rotation'):
        raw = None
        try:
            raw = props.get_string(key)
        except Exception:
            raw = None
        if raw is None:
            try:
                raw = props.get_value(key)
            except Exception:
                raw = None
        if raw is None:
            continue
        try:
            return int(raw) % 360
        except (TypeError, ValueError):
            pass
        try:
            return int(str(raw).strip()) % 360
        except (TypeError, ValueError):
            continue
    return 0


class CameraPortal:
    def __init__(self):
        self.bus = None
        self.cancel = Gio.Cancellable()
        self.fd = -1
        self.provider = None
        self.subscription = 0
        self.request = None
        self.closed = False

    def access(self, callback):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        token = 'luma_camera_' + uuid.uuid4().hex
        sender = self.bus.get_unique_name().lstrip(':').replace('.', '_')
        self.request = f'{PATH}/request/{sender}/{token}'

        def responded(_bus, _sender, _path, _interface, _signal, parameters):
            if self.closed:
                return
            self.bus.signal_unsubscribe(self.subscription)
            self.subscription = 0
            self.request = None
            response, _results = parameters.unpack()
            if response != 0:
                callback('Camera access was not granted. Allow Camera in privacy settings and try again.')
                return
            self.bus.call_with_unix_fd_list(PORTAL, PATH, CAMERA, 'OpenPipeWireRemote',
                GLib.Variant('(a{sv})', ({},)), GLib.VariantType.new('(h)'),
                Gio.DBusCallFlags.NONE, 5000, None, self.cancel, opened)

        def opened(bus, result):
            try:
                reply, descriptors = bus.call_with_unix_fd_list_finish(result)
                fd = descriptors.get(reply.unpack()[0])
            except GLib.Error:
                if not self.closed:
                    callback('Camera access is unavailable. Try again.')
                return
            if self.closed:
                os.close(fd)
                return
            self.fd = fd
            callback('')

        def requested(bus, result):
            try:
                (handle,) = bus.call_finish(result).unpack()
            except GLib.Error:
                if not self.closed:
                    callback('Camera access is unavailable. Try again.')
                return
            if self.closed or (self.request is not None and handle != self.request):
                bus.call(PORTAL, handle, 'org.freedesktop.portal.Request', 'Close',
                         None, None, Gio.DBusCallFlags.NONE, 1000, None, None)
                if not self.closed:
                    callback('Camera access is unavailable. Try again.')

        self.subscription = self.bus.signal_subscribe(PORTAL,
            'org.freedesktop.portal.Request', 'Response', self.request, None,
            Gio.DBusSignalFlags.NONE, responded)
        self.bus.call(PORTAL, PATH, CAMERA, 'AccessCamera',
            GLib.Variant('(a{sv})', ({'handle_token': GLib.Variant('s', token)},)),
            GLib.VariantType.new('(o)'), Gio.DBusCallFlags.NONE, -1,
            self.cancel, requested)

    def devices(self):
        """Worker-thread discovery; return real photographic Video/Source nodes."""
        Gst.init(None)
        self.provider = Gst.DeviceProviderFactory.get_by_name('pipewiredeviceprovider')
        if self.provider is None or self.provider.find_property('fd') is None:
            raise RuntimeError('The camera portal streaming component is unavailable.')
        self.provider.set_property('fd', self.fd)
        if not self.provider.start():
            raise RuntimeError('The camera service could not enumerate cameras.')
        devices = []
        seen = set()
        for candidate in self.provider.get_devices():
            props = candidate.get_properties()
            if props is None or props.get_string('media.class') != 'Video/Source':
                continue
            identifier = props.get_string('object.serial') or props.get_string('node.name') or candidate.get_display_name()
            if identifier in seen:
                continue
            caps = candidate.get_caps()
            selected = None
            for width, height in ((1280, 720), (640, 480)):
                preferred = Gst.Caps.from_string(f'video/x-raw,width={width},height={height}')
                intersection = caps.intersect(preferred)
                if not intersection.is_empty():
                    selected = intersection.fixate()
                    break
            if selected is None:
                raw = caps.intersect(Gst.Caps.from_string('video/x-raw'))
                if raw.is_empty():
                    continue
                selected = raw.fixate()
            structure = selected.get_structure(0)
            if structure.get_string('format') in ('GRAY8', 'GRAY16_LE', 'GRAY16_BE'):
                continue
            width, height = structure.get_value('width'), structure.get_value('height')
            # The software ISP offers several packed formats; BGRx is the one
            # every later element takes as it is. Ask for it only where it is
            # on offer: USB cameras have YUY2 or NV12.
            packed = caps.intersect(Gst.Caps.from_string(
                f'video/x-raw,format=BGRx,width={width},height={height}'))
            location = props.get_string('api.libcamera.location') or props.get_string('api.libcamera.Location') or ''
            location = 'front' if location in ('front', 'CameraLocationFront') else 'back' if location in ('back', 'CameraLocationBack') else 'external'
            seen.add(identifier)
            label = 'Front camera' if location == 'front' else 'Rear camera' if location == 'back' else props.get_string('node.description') or candidate.get_display_name()
            # Resolve the device-tree path for profile lookup: the portal
            # identifier (object.serial/node.name) is a PipeWire name, not
            # the media-graph identity the profile tables are keyed by.
            #
            # pipewiresrc can only negotiate the single format the PipeWire
            # node is currently streaming (configured by WirePlumber/libcamera).
            # Although the node advertises many sizes in its caps, requesting
            # any resolution other than the active one fails negotiation: the
            # media-controller link setup returns EBUSY and pipewiresrc
            # reports not-negotiated. The profile tables carry each sensor's
            # native still/viewfinder modes for the libcamerasrc path
            # (FP6/desktop); on the portal/pipewiresrc path all stream
            # dimensions must stay at the caps-negotiated preview size.
            # The profile lookup still provides focus_position and
            # preview_saturation, which are safe metadata on pipewiresrc
            # (the corresponding Gst properties do not exist and are
            # skipped by _set_if_supported).
            path = props.get_string('api.libcamera.path') or identifier
            # The mount rotation, for the shape of the picture: a quarter turn
            # is always left to us (PipeWire has no portrait sizes for such a
            # sensor). What a stream still needs is in its own tag, see
            # follow_stream_orientation(). Only genuine DT
            # overrides (the FP6 front-sensor _FP6_MOUNT_ROTATIONS entry) are
            # baked in here via _effective_mount_rotation(); the CCW->CW sign
            # conversion itself lives in image_rotation_from_mount().
            rotation = _effective_mount_rotation(path, _portal_rotation(props))
            _still_w, _still_h, focus = _still_capture_profile(path)
            devices.append(CameraDevice(identifier=identifier,
                label=label,
                location=location, rotation=rotation,
                rotation_known=path in _FP6_MOUNT_ROTATIONS,
                pixel_format='' if packed.is_empty() else 'BGRx',
                preview_width=width, preview_height=height,
                viewfinder_width=width, viewfinder_height=height,
                still_width=width, still_height=height,
                focus_position=focus,
                preview_saturation=_preview_saturation(path),
                portal_device=candidate))
        return tuple(devices)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.cancel.cancel()
        if self.subscription:
            self.bus.signal_unsubscribe(self.subscription)
            self.subscription = 0
        if self.request:
            self.bus.call(PORTAL, self.request, 'org.freedesktop.portal.Request',
                'Close', None, None, Gio.DBusCallFlags.NONE, 1000, None, None)
            self.request = None
        if self.provider:
            self.provider.stop()
            self.provider = None
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
