#!/bin/bash
# Hop sign-in from the login screen keeps the new session when the login
# screen goes away (gdm 0004: the greeter's cancel used to reset it).
#
# Run as root on a Luma test machine at the login screen, Hop on, owner
# signed out:  vm-sign-in-session.sh USER PASSWORD-FILE
set -euo pipefail

user=$1
password_file=$2
uid=$(id -u "$user")
socket=/run/luma-hop/auth.sock
connection=t$(date +%s)

hop() {
    python3 -I - "$socket" "$@" <<'EOF'
import socket, sys
path, op, *fields = sys.argv[1:]
body = b""
if op == "verify":
    body = open(fields.pop(), "rb").read().rstrip(b"\n")
header = "op=%s\n" % op + "".join(f + "\n" for f in fields) + "\n"
s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
s.settimeout(90)
s.connect(path)
s.send(header.encode() + body)
print(s.recv(4096).decode().replace("\n", " ").strip())
EOF
}

user_session() {
    loginctl list-sessions --no-legend | awk -v u="$uid" '$2 == u && $4 == "seat0" && $6 == "user" {print $1}'
}

greeter_session() {
    loginctl list-sessions --no-legend | awk '$4 == "seat0" && $6 == "greeter" {print $1}'
}

fail() { echo "FAIL: $*"; exit 1; }

[ -z "$(user_session)" ] || fail "$user already has a session on seat0"
greeter=$(greeter_session)
[ -n "$greeter" ] || fail "seat0 is not at the login screen"

reply=$(hop verify device=test connection="$connection" route=local name=Test "$password_file")
case $reply in *action=signed-in*) ;; *) fail "sign-in: $reply" ;; esac

session=""
for _ in $(seq 30); do
    session=$(user_session)
    [ -n "$session" ] && break
    sleep 1
done
[ -n "$session" ] || fail "no session for $user"

# The login screen going away is what ended the session.
loginctl terminate-session "$greeter" 2>/dev/null || true
for _ in $(seq 12); do
    sleep 5
    [ "$(loginctl show-session "$session" -p State --value 2>/dev/null)" = active ] ||
        fail "session $session ended: $(loginctl show-session "$session" -p State --value 2>&1)"
done
systemctl --user -M "$user@" is-active gnome-session@gnome.target >/dev/null ||
    fail "gnome-session@gnome.target is not active"

reply=$(hop end connection="$connection")
for _ in $(seq 10); do
    [ "$(loginctl show-session "$session" -p LockedHint --value)" = yes ] && break
    sleep 1
done
[ "$(loginctl show-session "$session" -p LockedHint --value)" = yes ] || fail "not locked after end: $reply"
echo "PASS: session $session stayed up 60 s after the login screen ended, locked on end"
