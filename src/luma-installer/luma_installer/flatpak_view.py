# SPDX-License-Identifier: Apache-2.0
"""A Flatpak's start under Luma's permissions (ADR-052, "What each format becomes").

Luma's flatpak (patch ``0001-run-luma-application-view``) starts an
application's sandbox through ``/usr/libexec/luma-flatpak-view``::

    luma-flatpak-view --app ID --instance N -- bwrap --args FD -- COMMAND...

with the environment flatpak gives bubblewrap (empty: flatpak passes the
sandbox's environment as ``--setenv`` arguments). This adds what the same
start of a store tree or capsule gets, and then runs bubblewrap:

* **Folders.** Every visible folder at the top of the home folder that the
  bundle does not already have (``fixed``: what its own metadata and the
  person's own overrides give it) appears at its real path, as the real
  folder when it is granted and as the refusal stub when it is not
  (``permission_views``). A refused read is an AVC that
  ``luma-refusal-watch`` names by the Flatpak's scope, so the person is
  offered the folder once, as for every other format. Bubblewrap runs inside
  the keeper's mount namespace (``luma-app-views.service``) and waits
  (``--block-fd``) until its binds exist and the grants are on top of them,
  so a later grant or revocation reaches the running application. A bundle
  that asks for the home folder gets no view: it is never narrowed (its
  protected paths are excluded by ``flatpak_permissions``).
* **Saved passwords.** The patched flatpak never lets an application's bus
  reach ``org.freedesktop.secrets``; it lets it reach
  ``capsule_secrets.flatpak_bus_name(ID)`` instead. Here a broker answers to
  that name, for this application only, and a relay in front of its bus
  exchanges the two names, exactly as for capsules (``capsule_secrets``).
* **Sound.** A bundle with ``--socket=pulseaudio`` gets its own PulseAudio
  server's socket (``app_sound``) where flatpak puts the session's, so its
  recording follows the microphone permission. When that server cannot start
  the place stays an empty file, never the session's socket.

What runs after the sandbox starts is one helper process per start, a child
of bubblewrap's own process: it puts the grants on top, owns the broker and
the relay, records the start for ``AppPermissions1`` and takes it all down when
bubblewrap exits. Anything that fails here starts the application as flatpak
asked, without a view (the fallback rule); only the Secret Service stays out
of reach when its broker cannot start.
"""
from __future__ import annotations

import configparser
import json
import os
import pwd
import select
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import app_identity, capsule_secrets, flatpak_permissions, permission_views

BWRAP = "/usr/bin/bwrap"
SANDBOX_BUS = "/run/flatpak/bus"
SANDBOX_PULSE = "/run/flatpak/pulse/native"
_BINDS = {"--bind", "--ro-bind", "--bind-try", "--ro-bind-try"}
ADOPTION_SECONDS = 90 * 24 * 3600


def log(text: str) -> None:
    print(f"luma-flatpak-view: {text}", file=sys.stderr, flush=True)


# -- reading what flatpak asked for ---------------------------------------------

def split(argv: list[str]) -> tuple[dict[str, str], list[str]]:
    """(options before ``--``, bubblewrap's command line)."""
    if "--" not in argv:
        raise ValueError("no -- before the bubblewrap command")
    position = argv.index("--")
    options: dict[str, str] = {}
    head = argv[:position]
    for index in range(0, len(head) - 1, 2):
        if head[index].startswith("--"):
            options[head[index][2:]] = head[index + 1]
    command = argv[position + 1:]
    if not command:
        raise ValueError("no bubblewrap command")
    return options, command


def bundled(command: list[str]) -> list[str]:
    """Every bubblewrap argument, those in ``--args FD`` included (read without moving the file offset)."""
    found: list[str] = []
    index = 1
    while index < len(command):
        argument = command[index]
        if argument == "--":
            break
        if argument == "--args" and index + 1 < len(command):
            data, offset = b"", 0
            try:
                descriptor = int(command[index + 1])
                while chunk := os.pread(descriptor, 1 << 16, offset):
                    data += chunk
                    offset += len(chunk)
            except (OSError, ValueError):
                data = b""
            found.extend(part.decode("utf-8", "surrogateescape") for part in data.split(b"\0") if part)
            index += 2
            continue
        found.append(argument)
        index += 1
    return found


def bus_upstream(arguments: list[str]) -> str:
    """The host socket flatpak binds at the sandbox's bus address."""
    upstream = ""
    for index, argument in enumerate(arguments[:-2]):
        if argument in _BINDS and arguments[index + 2] == SANDBOX_BUS:
            upstream = arguments[index + 1]
    return upstream


def instance_info(runtime: Path, instance: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    parser.optionxform = str  # type: ignore[assignment]
    try:
        parser.read_string((runtime / ".flatpak" / instance / "info").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, configparser.Error):
        pass
    return parser


def _override_filesystems(text: str | None) -> list[str]:
    return flatpak_permissions.filesystems_from_metadata(text or "")


def fixed_filesystems(app: str, info: configparser.ConfigParser, data_home: Path) -> list[str]:
    """What the sandbox has without Luma: the bundle's metadata and the person's own overrides."""
    found: list[str] = []
    app_path = info.get("Instance", "app-path", fallback="")
    if app_path:
        try:
            found += flatpak_permissions.filesystems_from_metadata(
                (Path(app_path).parent / "metadata").read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            pass
    backup = data_home / "luma/installer/permission-backups" / f"{app}.json"
    try:
        own = json.loads(backup.read_text(encoding="utf-8")).get("original_override")
    except (OSError, ValueError, AttributeError):
        try:
            own = (data_home / "flatpak/overrides" / app).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            own = None
    found += _override_filesystems(own)
    for path in (data_home / "flatpak/overrides/global", Path("/var/lib/flatpak/overrides") / app,
                 Path("/var/lib/flatpak/overrides/global")):
        try:
            found += _override_filesystems(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            pass
    return found


def secrets_requested(app: str, info: configparser.ConfigParser) -> str:
    """The broker name the patched flatpak gave this application's bus, or ""."""
    name = capsule_secrets.flatpak_bus_name(app)
    policy = info.get("Session Bus Policy", name, fallback="") if info.has_section("Session Bus Policy") else ""
    return name if policy in {"talk", "own"} else ""


def with_options(command: list[str], extra: list[str]) -> list[str]:
    """``extra`` after flatpak's own options (so its binds go on top), before the sandboxed command."""
    end = command.index("--", 1) if "--" in command[1:] else len(command)
    return [*command[:end], *extra, *command[end:]]


# -- the per-start helper ----------------------------------------------------------

# Schemas of the person's own (host) programs: never taken over by an application.
HOST_SCHEMAS = ("org.freedesktop.NetworkManager.Connection", "org.gnome.OnlineAccounts",
                "org.gnome.keyring.NetworkPassword", "org.gnome.keyring.Note", "org.gnome.keyring.ChainedKeyring",
                "org.gnome.keyring.EncryptionKey", "org.gnome.Evolution.Data.Source", "org.gnome.Geary",
                "org.freedesktop.Secret.Generic.ssh")


def _snapshot(data_home: Path, now: float) -> dict[str, object]:
    """When the broker first stood in front of the keyring for this person, and which
    Flatpaks were installed then (only those had entries saved before it)."""
    path = data_home / "luma/installer/flatpak-keyring/since.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(state, dict) and isinstance(state.get("apps"), list):
            return state
    except (OSError, ValueError):
        pass
    from .flatpak_guard import installed
    state = {"since": int(now), "apps": sorted(installed(data_home))}
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass
    return state


def keyring_adoption(app: str, data_home: Path, now: float | None = None) -> bool:
    """Whether the application may take over older, unmarked entries: only one installed before
    the broker first stood in front of the keyring, and for ninety days from then."""
    now = time.time() if now is None else now
    state = _snapshot(data_home, now)
    try:
        since = float(state["since"])
    except (KeyError, TypeError, ValueError):
        return False
    return app in (state.get("apps") or []) and now < since + ADOPTION_SECONDS


def adoptable(app: str):
    """An older entry an application may take over: one whose attributes name the application
    (``application=obsidian`` for md.obsidian.Obsidian), never a host program's kind of entry."""
    names = {app.lower(), app.rsplit(".", 1)[-1].lower()}

    def check(attributes: dict[str, str]) -> bool:
        if str(attributes.get("xdg:schema", "")) in HOST_SCHEMAS:
            return False
        if str(attributes.get("unique", "")).startswith("ssh-store:"):
            return False
        return any(str(value).lower() in names for key, value in attributes.items() if key != "xdg:schema")
    return check


def same_app_helper(app: str):
    """The process holding a broker name: another start's luma-flatpak-view of the same application."""
    def check(pid: int) -> bool:
        if app_identity.flatpak_scope_id(app_identity.scope_leaf(pid)) != app:
            return False
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            return False
        return any(part.endswith(b"luma-flatpak-view") for part in command)
    return check


def same_app(app: str):
    def check(pid: int) -> bool:
        return app_identity.flatpak_id(pid) == app
    return check


def sandbox_child(parent: int, me: int, timeout: float = 5.0) -> int:
    """Bubblewrap's sandbox process: the child of ``parent`` that is not this helper."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            children = Path(f"/proc/{parent}/task/{parent}/children").read_text().split()
        except OSError:
            return 0
        for child in children:
            if int(child) != me:
                return int(child)
        time.sleep(0.01)
    return 0


def _wait_for_exit(pid: int) -> None:
    try:
        descriptor = os.pidfd_open(pid)
    except (OSError, AttributeError):
        while True:
            try:
                os.kill(pid, 0)
            except OSError:
                return
            time.sleep(2)
    try:
        select.select([descriptor], [], [])
    finally:
        os.close(descriptor)


class Start:
    """One start of one Flatpak: what to add to bubblewrap, and the helper that keeps it."""

    def __init__(self, app: str, instance: str, arguments: list[str], *, home: Path, runtime: Path,
                 data_home: Path) -> None:
        """``arguments``: bubblewrap's options as flatpak gave them (``bundled``)."""
        self.app, self.instance, self.arguments = app, instance, arguments
        self.home, self.runtime, self.data_home = home, runtime, data_home
        self.info = instance_info(runtime, instance)
        self.view: permission_views.View | None = None
        self.static = False
        self.secrets = ""
        self.relay: capsule_secrets.Relay | None = None
        self.server: socket.socket | None = None
        self.broker: capsule_secrets.Broker | None = None
        self.sound = ""
        self.sound_targets: list[str] = []

    def plan_view(self) -> None:
        fixed = fixed_filesystems(self.app, self.info, self.data_home)
        level, fixed_folders = flatpak_permissions.level(fixed)
        if level == "all" or self.app.startswith(flatpak_permissions.FIRST_PARTY):
            return  # never narrowed: no view
        from . import sandbox_permissions
        permissions = sandbox_permissions.model()
        granted = permissions.granted_folders(self.app) if permissions is not None else set()
        view = permission_views.View(self.app, self.instance, granted, backend="bwrap", root=self.home)
        view.folders = [name for name in view.folders if name not in fixed_folders]
        if not view.folders:
            return
        if view.prepare():
            self.view = view
        else:
            self.view, self.static = view, True

    def plan_secrets(self) -> None:
        """The broker stands first; only then is the application's bus routed through the relay.
        Otherwise its bus is flatpak's own, where the Secret Service is out of reach."""
        self.secrets = secrets_requested(self.app, self.info)
        upstream = bus_upstream(self.arguments)
        if not self.secrets or not upstream or "/.dbus-proxy/" not in upstream:
            self.secrets = ""  # no filtered bus (or none asked for): nothing to stand in front of
            return
        broker = capsule_secrets.Broker(self.secrets, "flatpak:" + self.app,
                                        keyring_adoption(self.app, self.data_home),
                                        f"unix:path={self.runtime / 'bus'}", caller=same_app(self.app),
                                        owner_check=same_app_helper(self.app), adoptable=adoptable(self.app))
        if not broker.start():
            log(f"{self.app}: no broker for its keyring this start (the Secret Service stays out of reach)")
            broker.stop()
            self.secrets = ""
            return
        self.broker = broker
        root = self.runtime / "luma-permissions" / "flatpak"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.relay = capsule_secrets.Relay(root / f"{permission_views._component(self.instance)}.bus",
                                           Path(upstream), capsule_secrets.SERVICE, self.secrets)
        self.server = self.relay.listen()

    def plan_sound(self) -> None:
        context = self.info["Context"] if self.info.has_section("Context") else {}
        sockets = [item.strip() for item in str(context.get("sockets", "")).split(";")]
        declared = [item.strip().lstrip("!").split(":")[0] for item in str(context.get("filesystems", "")).split(";")]
        self.sound_targets = [SANDBOX_PULSE] if "pulseaudio" in sockets else []
        if any(item == "xdg-run/pulse" or item.startswith("xdg-run/pulse/") for item in declared):
            # Asked for the session's PulseAudio folder: it gets its own server there instead.
            self.sound_targets.append(f"/run/user/{os.getuid()}/pulse/native")
        if not self.sound_targets:
            return
        self.sound = "/dev/null"  # closed until its own server is there: never the session's socket
        from . import app_sound

        def quick(command, **keywords):
            return subprocess.run(command, **{**keywords, "timeout": min(float(keywords.get("timeout", 8)), 8.0)})
        path = app_sound.start(self.app, self.runtime, runner=quick)
        if path is None:
            log(f"{self.app}: its sound server did not start; no PulseAudio for this start")
            return
        self.sound = str(path)

    def extra(self, block: int) -> list[str]:
        options: list[str] = []
        if self.view is not None:
            binds = self.view.static_binds() if self.static else self.view.binds()
            for source, target in binds:
                options += ["--bind", source, target]
        if self.relay is not None:
            options += ["--bind", str(self.relay.path), SANDBOX_BUS]
        if self.sound:
            for target in self.sound_targets or [SANDBOX_PULSE]:
                options += ["--ro-bind", self.sound, target]
        if block >= 0:
            options += ["--block-fd", str(block)]
        return options

    def needs_helper(self) -> bool:
        return self.relay is not None or (self.view is not None and not self.static)

    def keeper(self) -> int:
        return self.view.keeper if self.view is not None and not self.static and self.view.keeper else 0

    def plan(self) -> dict[str, object]:
        """What bubblewrap gets: sent from the helper to the process that becomes bubblewrap."""
        return {"keeper": self.keeper(), "extra": self.extra(-1), "block": self.needs_helper()}

    # in the helper process, after the plan is sent
    def keep(self, parent: int, block: int) -> None:
        broker = self.broker
        try:
            if self.relay is not None and self.server is not None:
                self.relay.start(self.server)
            if self.view is not None and not self.static:
                child = sandbox_child(parent, os.getpid())
                self.view.grant_now(child)
                self.view.record()
        except Exception as error:  # noqa: BLE001 - the application starts all the same
            log(f"{self.app}: {error}")
        finally:
            try:
                os.write(block, b"1")
            except OSError:
                pass
            os.close(block)
        _wait_for_exit(parent)
        if self.view is not None and not self.static:
            self.view.close()
        if self.relay is not None:
            self.relay.stop()
        if broker is not None:
            broker.stop()


def _session_environment() -> tuple[Path, Path, Path]:
    uid = os.getuid()
    entry = pwd.getpwuid(uid)
    home = Path(entry.pw_dir).resolve()
    runtime = Path(f"/run/user/{uid}")
    os.environ.setdefault("HOME", str(home))
    os.environ.setdefault("XDG_RUNTIME_DIR", str(runtime))
    os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime / 'bus'}")
    os.environ.setdefault("PATH", "/usr/bin:/bin")
    data_home = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    return home, runtime, data_home


def helper(options: dict[str, str], arguments: list[str], parent: int, report: int, block: int) -> None:
    """The child that plans the start, reports the plan, and keeps the start while it runs.

    Everything that loads GLib (the permission store, the broker) happens
    here, never in the process that becomes bubblewrap."""
    home, runtime, data_home = _session_environment()
    app, instance = options.get("app", ""), options.get("instance", "")
    if not app_identity.valid_flatpak_id(app) or not instance.isdigit():
        raise ValueError("no application or instance")
    start = Start(app, instance, arguments, home=home, runtime=runtime, data_home=data_home)
    try:
        start.plan_view()
    except Exception as error:  # noqa: BLE001 - folders as flatpak gives them
        log(f"{app}: folders as flatpak gives them: {error}")
        start.view = None
    try:
        start.plan_secrets()
    except Exception as error:  # noqa: BLE001 - the Secret Service stays out of reach
        log(f"{app}: no keyring broker: {error}")
        start.relay = start.server = None
    try:
        start.plan_sound()
    except Exception as error:  # noqa: BLE001 - closed (plan_sound set /dev/null first)
        log(f"{app}: no sound for this start: {error}")
    plan = start.plan()
    with os.fdopen(report, "w") as stream:
        stream.write(json.dumps(plan))
    if plan["block"]:
        start.keep(parent, block)


def _read_plan(descriptor: int, timeout: float) -> dict[str, object] | None:
    data, deadline = b"", time.monotonic() + timeout
    with os.fdopen(descriptor, "rb") as stream:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([stream], [], [], max(0.0, deadline - time.monotonic()))
            if not ready:
                return None
            chunk = os.read(stream.fileno(), 65536)
            if not chunk:
                break
            data += chunk
    try:
        plan = json.loads(data.decode())
    except ValueError:
        return None
    if not isinstance(plan, dict) or not all(isinstance(item, str) for item in plan.get("extra", [])) or \
            not isinstance(plan.get("keeper", 0), int):
        return None
    return plan


PLAN_TIMEOUT = 30.0  # every step's own timeout is well under this


def main(argv: list[str] | None = None) -> int:
    """Run bubblewrap with the view; on any failure, exactly as flatpak asked."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] != ["--app"]:
        # Not started by Luma's flatpak for an application (FLATPAK_BWRAP, a --sandbox
        # start): bubblewrap as asked, nothing planned.
        os.execve(BWRAP, [BWRAP, *argv], dict(os.environ))
    try:
        options, command = split(argv)
    except ValueError as error:
        log(str(error))
        return 127
    environment = dict(os.environ)  # what flatpak gave bubblewrap (empty)
    final = command
    try:
        report_read, report_write = os.pipe()
        block_read, block_write = os.pipe()
        parent = os.getpid()
        pid = os.fork()
        if pid == 0:
            code = 0
            try:
                os.close(report_read)
                os.close(block_read)
                # flatpak's bundled arguments, read once before its descriptors are closed here
                arguments = bundled(command)
                keep = {0, 1, 2, report_write, block_write}
                for descriptor in _open_descriptors():
                    if descriptor not in keep:
                        try:
                            os.close(descriptor)
                        except OSError:
                            pass
                try:
                    os.setsid()
                except OSError:
                    pass
                helper(options, arguments, parent, report_write, block_write)
            except BaseException as error:  # noqa: BLE001
                log(f"starting as flatpak asked: {error}")
                code = 1
            os._exit(code)
        os.close(report_write)
        os.close(block_write)
        plan = _read_plan(report_read, PLAN_TIMEOUT)
        if plan is None:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
            log("no view for this start; starting as flatpak asked, without the session's sound")
            os.close(block_read)
            final = with_options(command, closed_sound(bundled(command)))
        else:
            extra = [str(item) for item in plan.get("extra") or []]
            if plan.get("block"):
                os.set_inheritable(block_read, True)
                extra += ["--block-fd", str(block_read)]
            else:
                os.close(block_read)
            keeper = int(plan.get("keeper") or 0)
            if keeper:
                join_keeper(keeper)  # bubblewrap starts inside the keeper's namespaces
            final = with_options(command, extra)
    except Exception as error:  # noqa: BLE001 - the fallback rule
        log(f"starting as flatpak asked: {error}")
        final = command
        try:
            final = with_options(command, closed_sound(bundled(command)))
        except Exception:  # noqa: BLE001
            pass
    try:
        os.execve(final[0], final, environment)
    except OSError as error:
        log(f"{final[0]}: {error}; starting as flatpak asked")
        os.execve(command[0], command, environment)
    return 127


def closed_sound(arguments: list[str]) -> list[str]:
    """Where flatpak gives the session's PulseAudio socket, an empty one: the fallback never
    gives an application the sound server that ignores the microphone permission."""
    targets = [arguments[index + 2] for index, argument in enumerate(arguments[:-2])
               if argument in _BINDS and (arguments[index + 2] == SANDBOX_PULSE or
                                          arguments[index + 2].endswith("/pulse/native"))]
    return [item for target in dict.fromkeys(targets) for item in ("--ro-bind", "/dev/null", target)]


KEEPER_UNIT = "luma-app-views.service"


def join_keeper(pid: int) -> None:
    """Join the keeper's user and mount namespaces through a pidfd, after checking that the
    process is still the person's keeper (its systemd unit), so a reused pid is never joined."""
    descriptor = os.pidfd_open(pid)
    try:
        cgroup = Path(f"/proc/{pid}/cgroup").read_text()
        if os.stat(f"/proc/{pid}").st_uid != os.getuid() or not any(
                line.rstrip("/").endswith("/" + KEEPER_UNIT) for line in cgroup.splitlines()):
            raise OSError(f"{pid} is not the keeper")
        os.setns(descriptor, os.CLONE_NEWUSER | os.CLONE_NEWNS)
    finally:
        os.close(descriptor)


def _open_descriptors() -> list[int]:
    try:
        return [int(name) for name in os.listdir("/proc/self/fd")]
    except OSError:
        return list(range(3, 1024))


if __name__ == "__main__":
    sys.exit(main())
