# SPDX-License-Identifier: GPL-3.0-only
"""Disposable native-host architecture probe; never a shipping browser backend.

Reuses the existing Viola Chromium executable over its anonymous DevTools pipe.
No TCP listener, production profile, downloaded engine, or sandbox bypass.
"""
from __future__ import annotations
import ctypes
import fcntl
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from concurrent.futures import Future


NATIVE_ENGINE_PROFILE = Path(__file__).parent.parent / 'native-engine-profile.json'
# DRM fourccs of the engine's capture formats (frame_receiver accepts these).
DMABUF_FOURCCS = {int.from_bytes(name, 'little') for name in (b'AR24', b'AB24')}
# Kernel drivers of render nodes whose DMA-BUF capture was checked on hardware
# (content read back from the imported texture). Others keep shared memory
# until they are checked: Adreno (msm) on Snapdragon X laptops.
DMABUF_CHECKED_DRIVERS = {'msm', 'msm_dpu'}


def render_node_drivers(root=Path('/dev/dri'), sysfs=Path('/sys/class/drm')):
    drivers = []
    for node in sorted(root.glob('renderD*')):
        try:
            drivers.append((sysfs / node.name / 'device' / 'driver').resolve(strict=True).name)
        except OSError:
            drivers.append('')
    return drivers


# Display drivers of virtual machines. They have a render node with or without
# 3D, so for them only an allocation tells whether a frame can live there.
VIRTUAL_GPUS = {'virtio-pci', 'virtio-mmio', 'virtio_gpu', 'vmwgfx', 'vboxvideo', 'qxl', 'bochs-drm',
                'cirrus-qemu', 'hyperv_drm'}


def can_allocate(node, library='libgbm.so.1'):
    """Allocate one small buffer on this render node as Chromium does, and export it."""
    descriptor = -1
    try:
        gbm = ctypes.CDLL(library)
        for name, result, arguments in (
                ('gbm_create_device', ctypes.c_void_p, [ctypes.c_int]),
                ('gbm_bo_create', ctypes.c_void_p, [ctypes.c_void_p] + [ctypes.c_uint32] * 4),
                ('gbm_bo_get_fd', ctypes.c_int, [ctypes.c_void_p]),
                ('gbm_bo_destroy', None, [ctypes.c_void_p]),
                ('gbm_device_destroy', None, [ctypes.c_void_p])):
            function = getattr(gbm, name)
            function.restype, function.argtypes = result, arguments
        descriptor = os.open(node, os.O_RDWR | os.O_CLOEXEC)
        device = gbm.gbm_create_device(descriptor)
        if not device:
            return False
        argb, rendering = int.from_bytes(b'AR24', 'little'), 1 << 2
        buffer = gbm.gbm_bo_create(device, 64, 64, argb, rendering)
        exported = gbm.gbm_bo_get_fd(buffer) if buffer else -1
        if exported >= 0:
            os.close(exported)
        if buffer:
            gbm.gbm_bo_destroy(buffer)
        gbm.gbm_device_destroy(device)
        return exported >= 0
    except (OSError, AttributeError):
        return False
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def gpu_can_hold_frames(root=Path('/dev/dri'), sysfs=Path('/sys/class/drm'), allocates=can_allocate):
    """Whether some render node can hold the engine's capture buffers.

    Without one (a virtual machine without 3D, a computer whose graphics
    driver has no render node) Chromium cannot capture a single DMA-BUF frame
    and every page would stay blank.
    """
    for node, driver in zip(sorted(root.glob('renderD*')), render_node_drivers(root, sysfs)):
        if driver not in VIRTUAL_GPUS or allocates(node):
            return True
    return False


def dmabuf_frames_available(display=None, drivers=None):
    """True when this host can take the engine's frames as DMA-BUFs.

    Needs a render node on a checked GPU driver, so Chromium's GPU process can
    allocate the capture buffers, and a GDK display that imports an ARGB
    format, so the frame is never copied through the CPU. A GPU-less machine
    (a VM or a CI worker on software rendering) keeps shared memory.
    """
    if drivers is None:
        drivers = render_node_drivers()
    if not DMABUF_CHECKED_DRIVERS.intersection(drivers):
        return False
    try:
        if display is None:
            import gi
            gi.require_version('Gdk', '4.0')
            from gi.repository import Gdk
            display = Gdk.Display.get_default()
        formats = display.get_dmabuf_formats() if display else None
        if formats is None:
            return False
        return any(formats.get_format(index)[0] in DMABUF_FOURCCS
                   for index in range(formats.get_n_formats()))
    except Exception:       # an older GDK without the query keeps shared memory
        return False


def native_frame_profile_flags(path=NATIVE_ENGINE_PROFILE, dmabuf_available=dmabuf_frames_available,
                               gpu_available=gpu_can_hold_frames):
    """Read the desktop producer's transport selection, outside user profiles.

    An installation without this optional packaged profile keeps its existing
    DMA transport wherever a GPU can hold the frames. Mobile producers do not install the desktop preview profile.
    The ARM desktop profile asks for shared memory, which costs a GPU readback,
    a full-frame copy and a full texture upload for every damaged frame; it is
    kept only where DMA-BUF frames cannot work (see dmabuf_frames_available).
    Shared-memory delivery still uses Chromium's GPU renderer and sandbox.
    """
    if path.is_symlink():
        raise ValueError('Invalid native engine profile file')
    if not path.exists():
        return [] if gpu_available() else ['--viola-native-shm-frame-probe']
    if not path.is_file():
        raise ValueError('Invalid native engine profile file')
    with path.open('rb') as stream:
        data = stream.read(4097)
    if len(data) > 4096:
        raise ValueError('Native engine profile is too large')
    profile = json.loads(data)
    if profile != {
            'schema': 'org.projectluma.viola.native-engine-profile/v1',
            'role': 'desktop-arm-preview',
            'frame_transport': 'shm'}:
        raise ValueError('Unsupported native engine profile')
    if dmabuf_available():
        return []
    return ['--viola-native-shm-frame-probe']


def run_patiently(engine, command, *, timeout, **options):
    """subprocess.run whose deadline starts once the engine has started, and
    which ends with the engine."""
    process = subprocess.Popen(command, **options)
    began = time.monotonic()
    while True:
        try:
            process.wait(min(1, timeout))
            return process
        except subprocess.TimeoutExpired:
            alive = engine.process.poll() is None
            if alive and getattr(engine, 'patient', False):
                began = time.monotonic()
            elif not alive or time.monotonic() - began >= timeout:
                process.kill()
                process.wait()
                raise


def take_profile(profile, *, limit=120, clock=time.monotonic, sleep=time.sleep):
    """One engine at a time in a profile; the lock's descriptor.

    A Viola that was just closed still writes it for a moment, on a busy
    computer for longer. The engine inherits the lock, so it also stands for an
    engine whose window is gone. Two never write one profile: when the other
    does not end, this start does.
    """
    path = profile.parent / (profile.name + '.lock')
    opened = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        # Above the two descriptors the engine gets by number.
        lock = fcntl.fcntl(opened, fcntl.F_DUPFD_CLOEXEC, 10)
    finally:
        os.close(opened)
    end = clock() + limit
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if clock() >= end:
                os.close(lock)
                raise TimeoutError('The last Viola of this profile has not ended') from None
            sleep(.1)
        except OSError:
            return lock     # a file system without locks
        else:
            return lock


class EnginePipe:
    patient = False

    def __init__(self, executable: Path, profile: Path, on_event, *, native_frame_probe=False, frame_socket=None, native_menu_probe=False, native_media_probe=False, on_closed=None, manual_browsing=False, reuse_profile=False):
        if manual_browsing and not native_frame_probe:
            raise ValueError('Manual browsing requires the native interactive host')
        frame_profile_flags = native_frame_profile_flags() if native_frame_probe else []
        if profile.exists() and any(profile.iterdir()) and not reuse_profile:
            raise ValueError("The architecture probe requires a new, empty profile")
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.executable, self.profile = executable, profile
        read_in, self.write_in = os.pipe()
        self.read_out, write_out = os.pipe()
        # Map anonymous descriptors in an exec-only child, without running
        # Python preexec_fn after GTK has started worker threads. Only OS-created
        # integer descriptors enter this script; executable/arguments use "$@".
        fd_setup = f'exec 3<&{read_in} 4>&{write_out}; '
        for original in (read_in, write_out):
            if original not in (3, 4):
                fd_setup += f'exec {original}>&-; '
        fd_setup += 'exec "$@"'
        self.native_new_tabs = native_frame_probe
        self.log = (profile.parent / (profile.name + '.log')).open('wb')
        from engine_display import EngineDisplay
        self.display = EngineDisplay(self.log) if native_frame_probe else None
        process_environment = self.display.environment() if self.display else os.environ.copy()
        if os.environ.get('VIOLA_QA_WINDOWS') == '1':
            process_environment['WAYLAND_DEBUG'] = '1'
        # This Chromium Wayland build rejects Vulkan surface creation, and
        # its Vulkan copy-output cleanup crashed on the actual Intel display.
        # Keep GPU/DMA-BUF rendering through ANGLE OpenGL instead.
        # The private display is never shown; the host gives each frame its
        # color state. With wp_color_manager_v1 on that display, GPU capture
        # is tagged BT.709/gamma 2.2, which the shared-memory transport
        # (engine patch 0002) rejects, so the page never appears. Keep the
        # engine on its default sRGB output for both transports.
        probe_flags = ['--viola-native-frame-probe', '--enable-logging=stderr',
                       '--disable-features=Vulkan,WaylandWpColorManagerV1', '--use-angle=gl',
                       # Chromium 151 names: these are already default-on with
                       # USE_VAAPI. Pin the supported GL path in our launcher;
                       # obsolete VaapiVideoDecoder flags do not select it.
                       '--enable-features=AcceleratedVideoDecoder,AcceleratedVideoDecodeLinuxGL,AcceleratedVideoDecodeLinuxZeroCopyGL',
                       '--force-device-scale-factor=1'] if native_frame_probe else []
        probe_flags.extend(frame_profile_flags)
        if manual_browsing:
            # This user-operated browser uses the pipe as internal IPC, not a
            # WebDriver session. Keep QA's normal automation marker unchanged.
            # Chromium's passkey/security-key dialog is a Views bubble on the
            # hidden engine display, so a WebAuthn request would wait on UI
            # the user never sees. Until the host owns that dialog, do not
            # advertise WebAuthn; sites then offer their other sign-in methods.
            probe_flags.append('--disable-blink-features=AutomationControlled,WebAuth')
            # Pages' console messages are INFO: a busy page would write what it
            # says to the profile's log, on the disk, for as long as it is open.
            probe_flags.append('--log-level=1')
        if native_media_probe:
            probe_flags.append('--viola-native-media-probe')
        if native_menu_probe:
            probe_flags.append('--viola-native-menu-probe')
        if frame_socket is not None:
            if not native_frame_probe:
                raise ValueError('Frame transport is available only in the explicit probe')
            probe_flags.append('--viola-native-frame-socket=' + str(frame_socket))
        lock = take_profile(profile)
        try:
            self.process = subprocess.Popen(
                ['/bin/bash', '-c', fd_setup, 'viola-native-probe',
                 str(executable)] + ([] if native_frame_probe else ['--headless=new']) + [
                 # Chromium's hidden native windows use GTK3; the visible host
                 # owns GTK4. The implicit GTK4 backend crashes during startup
                 # on Luma's patched toolkit in both released engines.
                 '--enable-gpu', '--gtk-version=3',
                 '--ozone-platform=wayland', '--remote-debugging-pipe',
                 '--no-first-run', '--disable-default-apps',
                 '--user-data-dir=' + str(profile), '--no-startup-window'] + probe_flags,
                stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
                env=process_environment,
                close_fds=True, pass_fds=(read_in, write_out, lock),
            )
        finally:
            os.close(lock)
        os.close(read_in); os.close(write_out)
        self.on_event = on_event
        self.on_closed = on_closed
        # A person's browser is starting: commands wait as long as the engine
        # lives. The host ends this when the first window is ready.
        self.patient = manual_browsing
        self.closing = False
        self.pipe_closed = False
        self.pending = {}
        self.next_id = 0
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.transport_metrics = {'write_wait_ms_max': 0, 'write_ms_max': 0,
                                  'event_callback_ms_max': 0, 'responses': 0}
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def open_external(self, uri):
        from urllib.parse import urlsplit
        if urlsplit(uri).scheme not in ('http', 'https', 'file'):
            return False
        if self.process.poll() is not None:
            return False
        # Reuse Chromium's singleton dispatch: it owns Mini routing, profile
        # cookies, redirects and callbacks. This process only forwards the URL.
        # A computer that is slow or busy can need long to start the helper:
        # ended too early, the link would be lost without a word.
        try:
            result = run_patiently(self, [str(self.executable),
            '--user-data-dir=' + str(self.profile), '--no-first-run', '--', uri],
            env=self.display.environment() if self.display else os.environ.copy(),
                stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, timeout=120)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    def request(self, method, params=None, session=None):
        # Serialize complete commands, but never hold the response registry
        # lock across a blocking pipe write. Chromium must be able to finish
        # earlier requests while the outgoing command pipe is backpressured.
        waiting = time.monotonic()
        with self.write_lock:
            writing = time.monotonic()
            metrics = getattr(self, 'transport_metrics', None)
            if metrics is not None:
                metrics['write_wait_ms_max'] = max(metrics['write_wait_ms_max'], (writing - waiting) * 1000)
            with self.lock:
                if self.pipe_closed:
                    raise RuntimeError('Viola engine pipe closed')
                self.next_id += 1
                key = self.next_id
                future = Future()
                future.command_id = key
                self.pending[key] = future
            message = {'id': key, 'method': method, 'params': params or {}}
            if session:
                message['sessionId'] = session
            try:
                data = json.dumps(message, separators=(',', ':')).encode() + b'\0'
                while data:
                    n = os.write(self.write_in, data)
                    data = data[n:]
                if metrics is not None:
                    metrics['write_ms_max'] = max(metrics['write_ms_max'], (time.monotonic() - writing) * 1000)
            except Exception as error:
                with self.lock:
                    abandoned = self.pending.pop(key, None)
                if abandoned and not abandoned.done():
                    abandoned.set_exception(error)
                raise
            return future

    def call(self, method, params=None, session=None, timeout=15):
        future = self.request(method, params, session)
        try:
            # A closed pipe answers every pending command, so this ends with
            # the engine at the latest.
            while self.patient:
                try:
                    return future.result(1)
                except TimeoutError:
                    if future.done():
                        raise
            return future.result(timeout)
        except TimeoutError as error:
            import traceback
            from command_timeout import EngineCommandTimeout
            with self.lock:
                if self.pending.get(future.command_id) is future:
                    self.pending.pop(future.command_id)
            callers = [{'file': Path(frame.filename).name, 'function': frame.name,
                        'line': frame.lineno}
                       for frame in traceback.extract_stack(limit=8)[:-1]]
            raise EngineCommandTimeout(method, timeout, callers) from error

    def _read(self):
        buffer = b''
        try:
            while data := os.read(self.read_out, 65536):
                buffer += data
                while b'\0' in buffer:
                    record, buffer = buffer.split(b'\0', 1)
                    if not record:
                        continue
                    message = json.loads(record)
                    if 'id' in message:
                        with self.lock:
                            future = self.pending.pop(message['id'], None)
                        if future:
                            metrics = getattr(self, 'transport_metrics', None)
                            if metrics is not None:
                                metrics['responses'] += 1
                            if 'error' in message:
                                future.set_exception(RuntimeError(str(message['error'])))
                            else:
                                future.set_result(message.get('result', {}))
                    else:
                        began = time.monotonic()
                        self.on_event(message)
                        metrics = getattr(self, 'transport_metrics', None)
                        if metrics is not None:
                            metrics['event_callback_ms_max'] = max(metrics['event_callback_ms_max'], (time.monotonic() - began) * 1000)
        finally:
            with self.lock:
                self.pipe_closed = True
                pending, self.pending = self.pending, {}
            for future in pending.values():
                if not future.done():
                    future.set_exception(RuntimeError('Viola engine pipe closed'))
            if self.on_closed and not self.closing:
                self.on_closed()

    def close(self):
        if self.closing:
            return
        self.closing = True
        if self.process.poll() is None:
            try:
                self.call('Browser.close', timeout=2)
            except Exception:
                pass
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
        self.reader.join(timeout=2)
        os.close(self.write_in); os.close(self.read_out)
        if self.display:
            self.display.close()
        self.log.close()
