# SPDX-License-Identifier: Apache-2.0
"""luma-hop-auth: the target-side password check for Hop (docs/hop/security.md).

The Hop host (system user luma-hop) talks to it over a SOCK_SEQPACKET socket,
one request per connection: header lines ``key=value``, an empty line, and for
``op=verify`` the password as the rest of the packet. Settings and the shell use
org.projectluma.HopAuth1 on the system bus.

luma-borrowd (docs/borrow) and luma-device-files ask ``op=check`` on the same socket: is this the
password of the account that runs you? Same PAM service and lockout, whether Hop
is on or off; nothing is unlocked and nobody is signed in.
"""

from __future__ import annotations

import grp
import json
import os
import pwd
import re
import select
import socket
import struct
import threading
import time

from gi.repository import Gio, GLib

from . import pam, policy, system

PAM_SERVICE = "luma-hop"
SOCKET_PATH = "/run/luma-hop/auth.sock"
HOST_USER = "luma-hop"
# luma-borrowd and luma-device-files are setgid to these; nobody is a member.
CHECK_GROUPS = ("luma-borrow", "luma-device-files")
HOST_UNITS = ("luma-hop-host.service",)
BUS_NAME = "org.projectluma.HopAuth1"
OBJECT_PATH = "/org/projectluma/HopAuth1"
MAX_PACKET = 4096
IDLE_EXIT = 600
OWNER_STATE = "auth-state.json"
NOTES = 20

ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
ROUTES = ("local", "direct", "relayed")
# How the host knows the viewer: "member" = its key is in the account's member bundle (Connect Sync, I-1);
# "listed" = only in the host's hand-written peers.json (development). Missing means "listed".
PEERS = ("member", "listed")
HOST_EVENTS = ("tunnel-open", "tunnel-refused", "tunnel-closed", "approval-asked", "approval-granted",
               "approval-denied", "session-start", "session-stop", "route-change")

INTROSPECTION = """
<node>
  <interface name="org.projectluma.HopAuth1">
    <method name="SetEnabled"><arg type="b" name="enabled" direction="in"/></method>
    <method name="Resume"/>
    <method name="Stop"><arg type="s" name="connection" direction="in"/></method>
    <method name="History">
      <arg type="u" name="limit" direction="in"/>
      <arg type="a(xssss)" name="events" direction="out"/>
    </method>
    <property name="Enabled" type="b" access="read"/>
    <property name="Paused" type="b" access="read"/>
    <property name="Owner" type="s" access="read"/>
    <method name="SetAskOwnDevices"><arg type="b" name="ask" direction="in"/></method>
    <property name="Sessions" type="a(sssx)" access="read"/>
    <property name="AskOwnDevices" type="b" access="read"/>
    <signal name="SignedIn"><arg type="s" name="device_name"/><arg type="s" name="action"/></signal>
    <signal name="StopRequested"><arg type="s" name="connection"/></signal>
  </interface>
</node>
"""


def clean_name(value: str) -> str:
    """A device name for logs and UI: printable, single line, at most 64 characters."""
    text = "".join(ch for ch in value if ch.isprintable())
    return text.strip()[:64] or "Unknown device"


def parse_request(packet: memoryview) -> tuple[dict[str, str], memoryview]:
    """Split a request into its header and the trailing secret (a view, never copied)."""
    # Scan in place: copying past the header would copy the secret into an immutable bytes.
    end = next((i for i in range(min(len(packet), 1024) - 1) if packet[i] == 10 and packet[i + 1] == 10), -1)
    if end <= 0:
        raise ValueError("no header end")
    header_bytes = bytes(packet[:end])
    header: dict[str, str] = {}
    for line in header_bytes.decode("utf-8").split("\n"):
        key, sep, value = line.partition("=")
        if not sep or not key or key in header:
            raise ValueError("bad header line")
        header[key] = value
    return header, packet[end + 2:]


def still_there(conn: socket.socket) -> bool:
    """The caller hasn't hung up: it sends one packet and waits, so there is nothing to read unless it did."""
    poll = select.poll()
    poll.register(conn, select.POLLIN | select.POLLRDHUP)
    return not poll.poll(0)


def format_reply(**fields) -> bytes:
    return "".join(f"{k.replace('_', '-')}={v}\n" for k, v in fields.items()).encode()


class Daemon:
    def __init__(self, state_dir="/var/lib/luma-hop", log_dir="/var/log/luma-hop", run_dir="/run/luma-hop",
                 checker=pam.check_password, target=system):
        self.state_dir, self.run_dir = state_dir, run_dir
        self.audit = system.Audit(os.path.join(log_dir, "audit.jsonl"))
        self.checker = checker
        self.target = target
        self.lock = threading.Lock()
        self.connections: dict[str, dict] = {}
        self.bus: Gio.DBusConnection | None = None
        self.last_activity = time.monotonic()
        self.loop = GLib.MainLoop()
        self.config = self._load("config.json", {"enabled": False})
        self.state = self._load_state(OWNER_STATE)   # of the account that turned Hop on
        self.noted: dict[int, tuple[float, int]] = {}

    def _note(self, uid: int, event: str, **fields):
        """An audit line that any account can cause: at most NOTES a minute for each, so nobody fills the disk."""
        since, lines = self.noted.get(uid, (0.0, 0))
        now = time.monotonic()
        if now - since >= 60:
            since, lines = now, 0
        self.noted[uid] = (since, lines + 1)
        if lines < NOTES:
            self.audit.write(event, **fields)

    # -- files -------------------------------------------------------------
    def _load(self, name, default):
        try:
            with open(os.path.join(self.state_dir, name)) as handle:
                value = json.load(handle)
            return value if isinstance(value, dict) else default
        except (OSError, ValueError):
            return default

    def _store(self, name, text):
        path = os.path.join(self.state_dir, name)
        fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(path + ".new", path)

    def _load_state(self, name: str) -> policy.State:
        try:
            return policy.State.from_json(json.dumps(self._load(name, {})))
        except (ValueError, TypeError, AttributeError):
            return policy.State()

    def _save_state(self, state: policy.State | None = None, name: str = OWNER_STATE):
        state = self.state if state is None else state
        state.prune(time.time())
        self._store(name, state.to_json())

    def _account_state(self, uid: int) -> tuple[policy.State, str]:
        """The lockout of one account's password: Hop and op=check count together. Accounts other than Hop's have
        their own, so nobody can pause somebody else's Hop."""
        if uid == self.config.get("owner_uid"):
            return self.state, OWNER_STATE
        name = f"auth-state-{uid}.json"
        return self._load_state(name), name

    def owner(self) -> tuple[str, int] | None:
        """The account that turned Hop on (P-4), if it is still a person's account."""
        name = self.config.get("owner")
        if not self.config.get("enabled") or not isinstance(name, str):
            return None
        try:
            entry = pwd.getpwnam(name)
        except KeyError:
            return None
        if entry.pw_uid < 1000 or entry.pw_uid != self.config.get("owner_uid") or entry.pw_uid == 65534:
            return None
        return name, entry.pw_uid

    # -- socket protocol ---------------------------------------------------
    def handle(self, header: dict[str, str], secret: memoryview, pid: int | None = None, waiting=lambda: True) -> bytes:
        op = header.get("op")
        if op == "verify":
            return self.verify(header, secret, pid, waiting)
        if op == "state":
            return self.report_state()
        if op == "end":
            return self.end(header.get("connection", ""), "host")
        if op == "audit":
            return self.host_audit(header)
        return format_reply(result="error", detail="unknown op")

    def report_state(self) -> bytes:
        owner = self.owner()
        if owner is None:
            return format_reply(result="off")
        return format_reply(result="ok", paused=int(self.state.paused), target=self.target.target_state(owner[1]))

    def verify(self, header: dict[str, str], secret: memoryview, pid: int | None = None, waiting=lambda: True) -> bytes:
        """``waiting``: the host still waits for the answer. It hangs up when the viewer may no longer come in (its
        device was removed, this one signed out) or when it is gone: nothing is opened for it then."""
        device, connection = header.get("device", ""), header.get("connection", "")
        route, peer = header.get("route", ""), header.get("peer", "listed")
        if not ID_RE.match(device) or not ID_RE.match(connection) or route not in ROUTES or peer not in PEERS:
            return format_reply(result="error", detail="bad request")
        name = clean_name(header.get("name", ""))
        ids = {"device": device, "name": name, "route": route, "connection": connection}
        owner = self.owner()
        if owner is None:
            self.audit.write("auth-refused", result="off", **ids)
            return format_reply(result="off")
        if connection in self.connections:
            return format_reply(result="error", detail="connection already signed in")
        user, uid = owner
        now = time.time()
        verdict, retry = self.state.check(device, now)
        if verdict != "ok":
            self.audit.write("auth-refused", result=verdict, **ids)
            return format_reply(result=verdict, retry_after=retry)

        before = self.target.target_state(uid)
        if not self.checker(PAM_SERVICE, user, secret):
            verdict, retry = self.state.record_failure(device, now)
            self._save_state()
            self.audit.write("auth-failed", result=verdict, **ids)
            if verdict == "paused":
                self.audit.write("paused", detail=f"{policy.TARGET_FAILURES} wrong passwords in 24 hours", **ids)
                self._emit_properties()
            return format_reply(result=verdict, retry_after=retry)

        self.state.record_success(device)
        if not waiting():
            self._save_state()
            self.audit.write("auth-refused", result="withdrawn", **ids)
            return format_reply(result="error", detail="withdrawn")
        presence, action, approval = "unattended", "none", "none"
        if before == "attended":
            presence = "attended"
            # A-1: the account's own devices come in on the password alone, unless the owner asked to be asked.
            if peer != "member" or self.config.get("ask_own_devices"):
                if not self.state.allow_approval(device, now):
                    self._save_state()
                    self.audit.write("approval-refused", result="limit", **ids)
                    return format_reply(result="approval-limit")
                approval = "ask"
        elif before == "locked":
            action = "unlocked"
        elif before == "signed-out":
            action = "signed-in"
        self._save_state()
        # S-3: on record, with the host watched, before anything opens: whatever ends from here on locks again.
        self.connections[connection] = {"device": device, "name": name, "route": route, "peer": peer,
                                        "started": int(now * 1_000_000), "action": action}
        self._mark_active()
        if pid is not None and not self._watch_host(connection, pid):
            self.end(connection, "host gone")
            return format_reply(result="error", detail="host gone")
        if action == "unlocked" and not self.target.unlock(uid):
            self.audit.write("unlock-failed", **ids)
            self.end(connection, "failed unlock")
            return format_reply(result="error", detail="unlock failed")
        if action == "signed-in":
            error = self.target.gdm_sign_in(user, secret)
            if error is None and not self.target.wait_for_session(uid):
                error = "session did not start"
            if error is not None:
                self.audit.write("sign-in-failed", detail=error, **ids)
                self.end(connection, "failed sign-in")
                return format_reply(result="error", detail="sign-in failed")
        if not waiting():
            self.end(connection, "host, before the answer")
            return format_reply(result="error", detail="withdrawn")
        self.audit.write("auth-ok", result=action if action != "none" else presence,
                         detail=f"peer={peer} approval={approval}", **ids)
        if action != "none":
            self._signed_in(name, action, now)
        self._emit_properties()
        return format_reply(result="ok", action=action, presence=presence, approval=approval)

    def check(self, header: dict[str, str], secret: memoryview, uid: int) -> bytes:
        """luma-borrowd, luma-device-files: is this the password of ``uid``, the account it runs as? It names a device for the lockout
        and never an account. Only the answer comes back: nothing opens, on this screen or elsewhere."""
        device = header.get("device", "")
        if not ID_RE.match(device):
            return format_reply(result="error", detail="bad request")
        ids = {"device": device, "name": clean_name(header.get("name", "")), "detail": f"uid {uid}"}
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = ""
        if not user or uid < 1000 or uid == 65534:
            self._note(uid, "check-refused", result="account", **ids)
            return format_reply(result="error", detail="not a person's account")
        state, name = self._account_state(uid)
        now = time.time()
        if state.paused and now - state.paused_at >= policy.TARGET_WINDOW and \
                not (self.config.get("enabled") and state is self.state):
            state.resume()   # Settings has a button only for Hop; without Hop the pause ends by itself, after a day
        verdict, retry = state.check(device, now)
        if verdict != "ok":
            self._note(uid, "check-refused", result=verdict, **ids)
            return format_reply(result=verdict, retry_after=retry)
        if self.checker(PAM_SERVICE, user, secret):
            state.record_success(device)
            self._save_state(state, name)
            self._note(uid, "check-ok", **ids)
            return format_reply(result="ok")
        verdict, retry = state.record_failure(device, now)
        self._save_state(state, name)
        self.audit.write("check-failed", result=verdict, **ids)
        if verdict == "paused":
            self.audit.write("paused", **ids | {"detail": f"uid {uid}: {policy.TARGET_FAILURES} wrong passwords in 24 hours"})
            self._emit_properties()
        return format_reply(result=verdict, retry_after=retry)

    def end(self, connection: str, by: str) -> bytes:
        entry = self.connections.pop(connection, None)
        if entry is None:
            return format_reply(result="error", detail="unknown connection")
        source, fd = entry.get("watch", (0, -1))
        if source:
            GLib.source_remove(source)
        if fd >= 0:
            os.close(fd)
        self._mark_active()
        owner = self.owner() or (self.config.get("owner"), self.config.get("owner_uid"))
        relocked = ""
        if entry["action"] in ("unlocked", "signed-in") and isinstance(owner[1], int):
            relocked = self.target.lock(owner[1])   # S-3: "locked", or "signed-out" if it would not lock
        self.audit.write("session-end", connection=connection, device=entry["device"], name=entry["name"],
                         route=entry["route"], result=relocked, detail=f"by {by}")
        self._emit_properties()
        return format_reply(result="ok", locked=int(bool(relocked)))

    def _watch_host(self, connection: str, pid: int) -> bool:
        """S-3: a host that exits without op=end (crash, kill) still ends its sessions."""
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            return False

        def gone(_fd, _cond):
            with self.lock:
                entry = self.connections.get(connection)
                if entry and entry.get("watch", (0, -1))[1] == fd:
                    entry["watch"] = (0, fd)   # this source removes itself
                    self.end(connection, "host exit")
            return False
        self.connections[connection]["watch"] = (GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, fd,
                                                                       GLib.IOCondition.IN, gone), fd)
        return True

    def _mark_active(self):
        # Survives a crash of this daemon (RuntimeDirectoryPreserve): the next start relocks.
        path = os.path.join(self.run_dir, "active")
        if self.connections:
            os.makedirs(self.run_dir, mode=0o755, exist_ok=True)
            with open(path, "w") as handle:
                handle.write("\n".join(self.connections) + "\n")
        elif os.path.exists(path):
            os.unlink(path)

    def relock_after_restart(self):
        path = os.path.join(self.run_dir, "active")
        if not os.path.exists(path):
            return
        owner = self.owner() or (self.config.get("owner"), self.config.get("owner_uid"))
        relocked = self.target.lock(owner[1]) if isinstance(owner[1], int) else ""
        self.audit.write("session-end", result=relocked, detail="by auth restart")
        os.unlink(path)

    def host_audit(self, header: dict[str, str]) -> bytes:
        event = header.get("event", "")
        if event not in HOST_EVENTS:
            return format_reply(result="error", detail="unknown event")
        fields = {}
        for key in ("device", "connection"):
            if header.get(key):
                if not ID_RE.match(header[key]):
                    return format_reply(result="error", detail="bad request")
                fields[key] = header[key]
        if header.get("name"):
            fields["name"] = clean_name(header["name"])
        if header.get("route") in ROUTES:
            fields["route"] = header["route"]
        for key in ("result", "detail"):
            if header.get(key):
                fields[key] = clean_name(header[key])
        self.audit.write(event, **fields)
        return format_reply(result="ok")

    def _signed_in(self, name: str, action: str, now: float):
        os.makedirs(self.run_dir, mode=0o755, exist_ok=True)
        path = os.path.join(self.run_dir, "last-sign-in")
        fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        with os.fdopen(fd, "w") as handle:
            json.dump({"time": int(now), "name": name, "action": action}, handle)
        os.replace(path + ".new", path)
        self._emit("SignedIn", GLib.Variant("(ss)", (name, action)))

    # -- serving ------------------------------------------------------------
    def serve_client(self, conn: socket.socket):
        buffer = bytearray(MAX_PACKET + 1)
        pam.lock_memory(buffer)
        try:
            conn.settimeout(10)
            pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            check_only = gid in self.check_gids()
            if not check_only and uid not in self.allowed_uids():
                self._note(uid, "caller-refused", detail=f"uid {uid}")
                return
            length = conn.recv_into(buffer, MAX_PACKET + 1)
            view = memoryview(buffer)[:length]
            if length == 0 or length > MAX_PACKET:
                conn.sendall(format_reply(result="error", detail="bad request"))
                return
            try:
                header, secret = parse_request(view)
            except (ValueError, UnicodeDecodeError):
                conn.sendall(format_reply(result="error", detail="bad request"))
                return
            with self.lock:
                self.last_activity = time.monotonic()
                if check_only:   # its one question, also when it runs as Hop's owner; nobody else may ask it
                    reply = self.check(header, secret, uid) if header.get("op") == "check" else \
                        format_reply(result="error", detail="unknown op")
                else:
                    reply = self.handle(header, secret, pid, lambda: still_there(conn))
            try:
                conn.sendall(reply)
            except OSError:
                with self.lock:   # the host never learned that it is in
                    if header.get("op") == "verify" and reply.startswith(b"result=ok\n"):
                        self.end(header.get("connection", ""), "host, before the answer")
        except OSError:
            pass
        finally:
            pam.wipe(buffer)
            conn.close()

    @staticmethod
    def check_gids() -> set[int]:
        """The groups of luma-borrowd and luma-device-files, as far as they are installed. Only those setgid programs
        can have them, so another program of the same person can't guess passwords here."""
        found = set()
        for name in CHECK_GROUPS:
            try:
                found.add(grp.getgrnam(name).gr_gid)
            except KeyError:
                pass
        return found

    def allowed_uids(self) -> set[int]:
        # Root, the system Hop host, and a Hop host running in the owner's own session
        # (it still needs the password, and the lockout applies).
        allowed = {0}
        if isinstance(self.config.get("owner_uid"), int) and self.config.get("enabled"):
            allowed.add(self.config["owner_uid"])
        try:
            allowed.add(pwd.getpwnam(HOST_USER).pw_uid)
        except KeyError:
            pass
        return allowed

    def _on_accept(self, listener: socket.socket, _cond) -> bool:
        try:
            conn, _ = listener.accept()
        except OSError:
            return True
        threading.Thread(target=self.serve_client, args=(conn,), daemon=True).start()
        return True

    # -- D-Bus ----------------------------------------------------------------
    def _emit(self, signal: str, args: GLib.Variant):
        if self.bus is not None:
            GLib.idle_add(lambda: self.bus.emit_signal(None, OBJECT_PATH, BUS_NAME, signal, args) and False)

    def _emit_properties(self):
        if self.bus is None:
            return
        changed = {"Enabled": GLib.Variant("b", bool(self.config.get("enabled"))),
                   "Paused": GLib.Variant("b", self.state.paused),
                   "Owner": GLib.Variant("s", str(self.config.get("owner") or "")),
                   "Sessions": self._sessions_variant(),
                   "AskOwnDevices": GLib.Variant("b", bool(self.config.get("ask_own_devices")))}
        args = GLib.Variant("(sa{sv}as)", (BUS_NAME, changed, []))
        GLib.idle_add(lambda: self.bus.emit_signal(None, OBJECT_PATH, "org.freedesktop.DBus.Properties",
                                                   "PropertiesChanged", args) and False)

    def _sessions_variant(self):
        return GLib.Variant("a(sssx)", [(c, e["name"], e["route"], e["started"])
                                        for c, e in sorted(self.connections.items())])

    def _get_property(self, _bus, _sender, _path, _iface, name):
        with self.lock:
            if name == "Enabled":
                return GLib.Variant("b", bool(self.config.get("enabled")))
            if name == "Paused":
                return GLib.Variant("b", self.state.paused)
            if name == "Owner":
                return GLib.Variant("s", str(self.config.get("owner") or ""))
            if name == "Sessions":
                return self._sessions_variant()
            if name == "AskOwnDevices":
                return GLib.Variant("b", bool(self.config.get("ask_own_devices")))
        return None

    def _authorize(self, sender: str, action: str, then):
        subject = ("system-bus-name", {"name": GLib.Variant("s", sender)})
        args = GLib.Variant("((sa{sv})sa{ss}us)", (subject, action, {}, 1, ""))

        def done(bus, result):
            try:
                allowed = bus.call_finish(result).unpack()[0][0]
            except GLib.Error:
                allowed = False
            then(allowed)

        self.bus.call("org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority",
                      "org.freedesktop.PolicyKit1.Authority", "CheckAuthorization", args,
                      GLib.VariantType("((bba{ss}))"), Gio.DBusCallFlags.NONE, 120000, None, done)

    def _caller_uid(self, sender: str) -> int:
        reply = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                   "GetConnectionUnixUser", GLib.Variant("(s)", (sender,)),
                                   GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, -1, None)
        return reply.unpack()[0]

    def _method_call(self, _bus, sender, _path, _iface, method, params, invocation):
        self.last_activity = time.monotonic()
        denied = lambda: invocation.return_dbus_error("org.freedesktop.DBus.Error.AccessDenied", "Not allowed")
        if method == "SetEnabled":
            enabled = params.unpack()[0]
            action = "org.projectluma.hop.enable" if enabled else "org.projectluma.hop.disable"

            def then(allowed):
                if not allowed:
                    return denied()
                try:
                    self.set_enabled(enabled, self._caller_uid(sender))
                except (ValueError, GLib.Error, OSError) as error:
                    return invocation.return_dbus_error("org.projectluma.HopAuth1.Error.Failed", str(error))
                invocation.return_value(None)
            self._authorize(sender, action, then)
        elif method == "Resume":
            def then(allowed):
                if not allowed:
                    return denied()
                try:
                    uid = self._caller_uid(sender)
                except GLib.Error:
                    return denied()
                self.resume(uid)
                self._emit_properties()
                invocation.return_value(None)
            self._authorize(sender, "org.projectluma.hop.enable", then)
        elif method == "Stop":
            connection = params.unpack()[0]

            def then(allowed):
                if not allowed:
                    return denied()
                with self.lock:
                    known = connection in self.connections
                    if known:
                        self.end(connection, "settings")
                if not known:
                    return invocation.return_dbus_error("org.projectluma.HopAuth1.Error.Unknown", "No such session")
                self._emit("StopRequested", GLib.Variant("(s)", (connection,)))
                invocation.return_value(None)
            self._authorize(sender, "org.projectluma.hop.disable", then)
        elif method == "SetAskOwnDevices":
            ask = params.unpack()[0]

            # Asking is stricter (no admin, like turning Hop off); not asking lets devices in unattended (admin).
            def then(allowed):
                if not allowed:
                    return denied()
                try:
                    self.set_ask_own_devices(ask)
                except OSError as error:
                    return invocation.return_dbus_error("org.projectluma.HopAuth1.Error.Failed", str(error))
                invocation.return_value(None)
            self._authorize(sender, "org.projectluma.hop.disable" if ask else "org.projectluma.hop.enable", then)
        elif method == "History":
            limit = params.unpack()[0]

            def then(allowed):
                if not allowed:
                    return denied()
                rows = [(int(r.get("time", 0)), r.get("event", ""), r.get("name", ""), r.get("route", ""),
                         r.get("result", "")) for r in self.audit.recent(limit)]
                invocation.return_value(GLib.Variant("(a(xssss))", (rows,)))
            self._authorize(sender, "org.projectluma.hop.read", then)
        else:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)

    def resume(self, uid: int):
        """The owner's Hop, and what op=check paused for the caller's own account."""
        with self.lock:
            self.state.resume()
            self._save_state()
            state, name = self._account_state(uid)
            if state.paused:
                state.resume()
                self._save_state(state, name)
            self.audit.write("resumed")

    def set_enabled(self, enabled: bool, uid: int):
        with self.lock:
            if enabled:
                entry = pwd.getpwuid(uid)
                if uid < 1000 or uid == 65534:
                    raise ValueError("Hop is turned on from a person's account")
                if uid != self.config.get("owner_uid"):
                    # Each password keeps its own count: what op=check counted for this account goes on with Hop.
                    before, (self.state, _name) = self.config.get("owner_uid"), self._account_state(uid)
                    if isinstance(before, int):
                        self._save_state(self._load_state(OWNER_STATE), f"auth-state-{before}.json")
                    self._save_state()
                self.config = {"enabled": True, "owner": entry.pw_name, "owner_uid": uid,
                               "ask_own_devices": bool(self.config.get("ask_own_devices"))}
            else:
                self.config = dict(self.config, enabled=False)
                for connection in list(self.connections):
                    self.end(connection, "hop turned off")
                    self._emit("StopRequested", GLib.Variant("(s)", (connection,)))
            self._store("config.json", json.dumps(self.config, sort_keys=True))
            self.audit.write("enabled" if enabled else "disabled", name=self.config.get("owner", ""))
        self.target.set_units(enabled, HOST_UNITS)
        self._emit_properties()

    def set_ask_own_devices(self, ask: bool):
        with self.lock:
            self.config = dict(self.config, ask_own_devices=bool(ask))
            self._store("config.json", json.dumps(self.config, sort_keys=True))
            self.audit.write("ask-own-devices", result="on" if ask else "off")
        self._emit_properties()

    def _on_bus(self, bus, _name):
        self.bus = bus
        info = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION).interfaces[0]
        bus.register_object(OBJECT_PATH, info, self._method_call, self._get_property, None)

    def _idle_check(self) -> bool:
        if not self.connections and time.monotonic() - self.last_activity > IDLE_EXIT and \
                not self.lock.locked():
            self.loop.quit()
            return False
        return True

    def run(self, listener: socket.socket | None) -> int:
        self.audit.prune(time.time())
        with self.lock:
            self.relock_after_restart()
        if listener is not None:
            GLib.io_add_watch(listener.fileno(), GLib.IO_IN, lambda _fd, cond: self._on_accept(listener, cond))
        Gio.bus_own_name(Gio.BusType.SYSTEM, BUS_NAME, Gio.BusNameOwnerFlags.NONE, self._on_bus, None,
                         lambda *_: self.loop.quit())
        GLib.timeout_add_seconds(60, self._idle_check)
        self.loop.run()
        return 0


def listener_from_systemd() -> socket.socket | None:
    if os.environ.get("LISTEN_PID") == str(os.getpid()) and os.environ.get("LISTEN_FDS") == "1":
        return socket.socket(fileno=3)
    return None


def main() -> int:
    os.umask(0o077)
    return Daemon().run(listener_from_systemd())
