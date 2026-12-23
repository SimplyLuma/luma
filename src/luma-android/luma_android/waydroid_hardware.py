# SPDX-License-Identifier: GPL-3.0-or-later
"""Admit trusted Android callers before Waydroid host-service dispatch.

The provider owns the implementation and wire protocol. This process-local
adapter wraps its Binder service constructor without replacing provider files.
It is specific to the existing user-zero, non-UID-remapped Waydroid transport.
"""
from __future__ import annotations

import fcntl
import os
import struct
import time
from pathlib import Path

INTERFACE = 'lineageos.waydroid.IHardware'
SERVICE_NAME = 'waydroidhardware'
EX_SECURITY = -1
EX_UNSUPPORTED_OPERATION = -7


def exception_reply(local, code, message):
    reply = local.new_reply()
    # python-gbinder accepts an unsigned word even for AIDL signed int32.
    reply.append_int32(code & 0xffffffff)
    reply.append_string16(message)
    reply.append_int32(0)  # No remote stack trace payload.
    return reply, 0


def admitted(request, allowed_uids=(0, 1000)) -> bool:
    try:
        uid = request.sender_euid()
    except Exception:
        return False
    # These are kernel Binder credentials, not a parcel field or property.
    return type(uid) is int and uid in allowed_uids


class RetryBackoff:
    """Pace the provider's registration retries.

    Waydroid's service threads call add_service() again as soon as it
    returns. When the presence handler or the registration fails, for
    example after the container's servicemanager went away, that loop
    retries without a pause and spins a CPU and the journal for as long as
    the session lives. Waiting here between failed attempts bounds it to
    one attempt per `maximum` seconds; a registration that succeeds resets
    the delay.
    """

    def __init__(self, initial=0.5, maximum=10.0, sleep=time.sleep):
        self.initial = initial
        self.maximum = maximum
        self.sleep = sleep
        self.delay = initial

    def failed(self):
        self.sleep(self.delay)
        self.delay = min(self.delay * 2, self.maximum)

    def succeeded(self):
        self.delay = self.initial


class GuardedServiceManager:
    def __init__(self, backend, *args, interface=INTERFACE, allowed_uids=(0, 1000),
                 last_operation=7, backoff=None, **kwargs):
        self.interface = interface
        self.allowed_uids = allowed_uids
        self.last_operation = last_operation
        self.backoff = backoff if backoff is not None else RetryBackoff()
        self.manager = backend.ServiceManager(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.manager, name)

    def add_presence_handler(self, handler):
        status = self.manager.add_presence_handler(handler)
        if not status:
            self.backoff.failed()
        return status

    def add_service_sync(self, name, local):
        status = self.manager.add_service_sync(name, local)
        if status:
            self.backoff.failed()
        else:
            self.backoff.succeeded()
        return status

    def new_local_object(self, interface, handler):
        if interface != self.interface:
            raise RuntimeError('Unexpected Android host service interface')

        def guarded(request, code, flags):
            # Preinstalled images are replaced by Luma's verified host update
            # path. Guest-supplied image paths never authorize host-root writes.
            image_replacement = self.interface == INTERFACE and code in (5, 6)
            if image_replacement or not admitted(request, self.allowed_uids):
                # AIDL SecurityException, including the empty remote-stack
                # header. Raw transport errors are normalized by libgbinder
                # and cannot reliably distinguish permission from absence.
                return exception_reply(local, EX_SECURITY, 'Android host service access denied')
            if code not in range(1, self.last_operation + 1):
                return exception_reply(local, EX_UNSUPPORTED_OPERATION,
                                       'Unsupported Android host operation')
            return handler(request, code, flags)

        local = self.manager.new_local_object(interface, guarded)
        return local


class GuardedGbinder:
    def __init__(self, backend, *, interface=INTERFACE, allowed_uids=(0, 1000),
                 last_operation=7):
        self.backend = backend
        self.policy = dict(interface=interface, allowed_uids=allowed_uids,
                           last_operation=last_operation)
        # One pace per provider: every retry builds a new ServiceManager.
        self.backoff = RetryBackoff()

    def ServiceManager(self, *args, **kwargs):
        return GuardedServiceManager(self.backend, *args, **self.policy,
                                     backoff=self.backoff, **kwargs)

    def __getattr__(self, name):
        return getattr(self.backend, name)


def install_guard(hardware, *, interface=INTERFACE, service_name=SERVICE_NAME,
                  allowed_uids=(0, 1000), last_operation=7):
    if hardware.INTERFACE != interface or hardware.SERVICE_NAME != service_name:
        raise RuntimeError('Unsupported Android host transport')
    policy = dict(interface=interface, allowed_uids=allowed_uids,
                  last_operation=last_operation)
    if isinstance(hardware.gbinder, GuardedGbinder):
        if hardware.gbinder.policy != policy:
            raise RuntimeError('Android host admission policy changed during startup')
    else:
        hardware.gbinder = GuardedGbinder(hardware.gbinder, **policy)


def install_session_guards(clipboard, user_monitor):
    for provider, descriptor, name in (
        (clipboard, 'lineageos.waydroid.IClipboard', 'waydroidclipboard'),
        (user_monitor, 'lineageos.waydroid.IUserMonitor', 'waydroidusermonitor'),
    ):
        # These clients run in system_server. APKs use Android clipboard/focus
        # and package APIs, which enforce the application's own permissions.
        install_guard(provider, interface=descriptor, service_name=name,
                      allowed_uids=(1000,), last_operation=2)


def verify_confinement(enforce: Path, current: Path):
    if enforce.exists():
        context = current.read_text().strip().split(':')
        if len(context) < 4 or context[2] != 'waydroid_t':
            raise RuntimeError('Android container is outside its Waydroid SELinux domain')


MIRRORED_LIMITS = ('memory.high', 'memory.max', 'pids.max')
PAGE = 4096


def profile_limits(environ, meminfo=Path('/proc/meminfo')):
    """The hardware profile's ceilings for the payload cgroup LXC creates.

    LXC puts Android in lxc.payload.waydroid at the top of the hierarchy,
    outside waydroid-container.service, so the MemoryHigh=, MemoryMax= and
    TasksMax= the policy generator sets on the unit never bounded Android.
    The generator passes the same profile values in the environment; the
    unit's cgroup files are not readable in the container's SELinux domain.
    """
    total = 0
    for line in meminfo.read_text().splitlines():
        fields = line.split()
        if fields[:1] == ['MemTotal:'] and len(fields) > 1 and fields[1].isdigit():
            total = int(fields[1]) * 1024
    limits = {}
    for name, key in (('memory.high', 'LUMA_ANDROID_MEMORY_HIGH_PERCENT'),
                      ('memory.max', 'LUMA_ANDROID_MEMORY_MAX_PERCENT')):
        value = environ.get(key, '')
        if total and value.isdigit() and 0 < int(value) <= 100:
            limits[name] = str(total * int(value) // 100 // PAGE * PAGE)
    tasks = environ.get('LUMA_ANDROID_TASKS_MAX', '')
    if tasks.isdigit() and int(tasks) > 0:
        limits['pids.max'] = tasks
    return limits


def container_defines(limits):
    # Android's libprocessgroup puts every service and app in its own
    # uid_N/pid_N cgroup and kills that cgroup to end them. On a read-only
    # mount it cannot, so a framework restart left every app of the previous
    # generation running. The container's cgroup namespace keeps the
    # writable view inside its own payload cgroup.
    defines = ['-s', 'lxc.mount.auto=cgroup:rw:force']
    for name in MIRRORED_LIMITS:
        if name in limits:
            defines += ['-s', f'lxc.cgroup2.{name}={limits[name]}']
    return defines


def install_container_policy(run, defines):
    """Add Luma's container settings to the provider's lxc-start command."""
    original = run.user
    current = getattr(original, 'luma_container_defines', None)
    if current is not None:
        if current != tuple(defines):
            raise RuntimeError('Android container policy changed during startup')
        return

    def user(args, command, *rest, **kwargs):
        if isinstance(command, list) and command[:1] == ['lxc-start'] and '--' in command:
            split = command.index('--')
            command = command[:split] + list(defines) + command[split:]
        return original(args, command, *rest, **kwargs)

    user.luma_container_defines = tuple(defines)
    run.user = user


VIDIOC_QUERYCAP = 0x80685600
V4L2_CAP_VIDEO_CAPTURE = 0x00000001
V4L2_CAP_VIDEO_CAPTURE_MPLANE = 0x00001000
V4L2_CAP_VIDEO_M2M_MPLANE = 0x00004000
V4L2_CAP_VIDEO_M2M = 0x00008000
V4L2_CAP_META_CAPTURE = 0x00800000
V4L2_CAP_IO_MC = 0x20000000
V4L2_CAP_DEVICE_CAPS = 0x80000000
HOST_CAMERA_CAPS = (V4L2_CAP_VIDEO_CAPTURE | V4L2_CAP_VIDEO_CAPTURE_MPLANE |
                    V4L2_CAP_META_CAPTURE)


def video_node_caps(path, opener=os.open, ioctl=fcntl.ioctl):
    """The node's V4L2 device capabilities, or None when it cannot be queried."""
    try:
        fd = opener(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        cap = bytearray(104)
        ioctl(fd, VIDIOC_QUERYCAP, cap)
    except OSError:
        return None
    finally:
        os.close(fd)
    capabilities, device_caps = struct.unpack_from('<II', cap, 84)
    return device_caps if capabilities & V4L2_CAP_DEVICE_CAPS else capabilities


def host_owned_camera(caps) -> bool:
    """A media-controller capture node: part of a camera pipeline the host runs.

    Intel IPU, other ISP and CSI-2 receiver capture nodes (V4L2_CAP_IO_MC)
    carry raw sensor data only after the host's libcamera configures the
    media graph and processes every frame. Android's external camera HAL
    opens /dev/video* by itself, so it can never use them, and with access it
    probes, reformats or streams them under the host camera service. UVC
    webcams and codecs are not media-controller centric and still reach
    Android, which opens them only while an app uses the camera.
    """
    return (caps is not None and bool(caps & V4L2_CAP_IO_MC) and
            bool(caps & HOST_CAMERA_CAPS) and
            not caps & (V4L2_CAP_VIDEO_M2M | V4L2_CAP_VIDEO_M2M_MPLANE))


class VideoNodeGlob:
    """The provider's glob module with host-owned camera nodes withheld.

    The provider bind-mounts every /dev/video* node into the container and
    makes it world-writable. Both come from glob('/dev/video*'), in the node
    and permission setup; host-owned camera nodes leave both lists.
    """

    def __init__(self, backend, caps=video_node_caps):
        self.backend = backend
        self.caps = caps

    def glob(self, pattern, *args, **kwargs):
        paths = self.backend.glob(pattern, *args, **kwargs)
        if pattern != '/dev/video*':
            return paths
        return [path for path in paths if not host_owned_camera(self.caps(path))]

    def __getattr__(self, name):
        return getattr(self.backend, name)


def install_video_node_policy(*modules, caps=video_node_caps):
    for module in modules:
        current = module.glob
        if isinstance(current, VideoNodeGlob):
            continue
        module.glob = VideoNodeGlob(current, caps)


def main():
    import os
    import sys
    if os.getuid() != 0:
        raise SystemExit('The Android container service requires its system identity.')
    from .kernel import require_android_page_size
    require_android_page_size()
    verify_confinement(Path('/sys/fs/selinux/enforce'), Path('/proc/self/attr/current'))
    sys.path.insert(0, '/usr/lib/waydroid')
    import tools
    import tools.helpers.run
    import tools.actions.container_manager
    import tools.helpers.lxc
    from tools.interfaces import IHardware
    install_guard(IHardware)
    install_video_node_policy(tools.helpers.lxc, tools.actions.container_manager)
    install_container_policy(tools.helpers.run, container_defines(profile_limits(os.environ)))
    from . import time_zone
    follower = time_zone.TimeZoneFollower()
    time_zone.install(tools.actions.container_manager, follower)
    _host_changes = time_zone.watch_host(follower)
    sys.argv = ['waydroid', 'container', 'start']
    os.umask(0o022)
    return tools.main()


def disable_legacy_clipboard(provider):
    # Luma's matched image serves HIDL clipboard inside its native Wayland
    # composer. Do not also publish the unused Python/AIDL host clipboard.
    if not hasattr(provider, 'canClip'):
        raise RuntimeError('Unsupported legacy Android clipboard provider')
    provider.canClip = False
