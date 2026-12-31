#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
#
# Release gate: apps stay open when the desktop changes, from the first sign-in on (src/luma-hold). Run as root inside a
# disposable gate VM installed from the candidate. Prints one JSON line per check ({"check", "result":
# "pass"|"fail"|"skip", "detail"}) and exits 1 if any check failed. Everything it adds is removed again.
#
#   apps-stay-open.sh [--desktop MOD]...
#
# A person who was never here before signs in at the real login screen (GDM signs them in by itself), opens an app, gets
# a desktop in Mods, changes to it and back: the app's process and window stay, and nobody signs in again. Then the ways
# back: a hold that doesn't answer or can't start costs the sign-in a second, twice are enough, the next version is
# tried again; and off stays off. So does a desktop that falls again and again, a controller that hangs has an end, a
# remote sign-in is none of this, and nothing is left of the login screen. Without the Mods' channel the change itself is
# skipped, and says so.
set -uo pipefail
mods=()
while [ $# -gt 0 ]; do
  case "$1" in
    --desktop) mods+=("${2:?}"); shift 2 ;;
    *) printf 'usage: %s [--desktop MOD]...\n' "$0" >&2; exit 2 ;;
  esac
done
[ "${#mods[@]}" -gt 0 ] || mods=(gnome)
user=luma-gate-open; uid=; failed=0
lib=/usr/libexec/luma-swap; gdm=/etc/gdm/custom.conf; dropin=/run/systemd/system/luma-hold@.service.d

emit() {
  python3 -c 'import json, sys; print(json.dumps({"check": sys.argv[1], "result": sys.argv[2], "detail": sys.argv[3][-600:]}))' "$1" "$2" "$3"
  [ "$2" != fail ] || failed=1
}
check() { if [ "$2" = "$3" ]; then emit "$1" pass "$3"; else emit "$1" fail "expected '$2', got '$3'; $(tail -n 4 <<<"${4:-}")"; fi; }
[ -x "$lib/luma-hold-session" ] || { emit apps-stay-open skip 'luma-hold is not in this image'; exit 0; }

cleanup() {
  systemctl kill --signal=CONT luma-swapd.service; systemctl stop gdm.service "gnome-headless-session@$user.service" 2>/dev/null
  loginctl disable-linger "$user" 2>/dev/null; umount /usr/share/luma/desktops/*/start 2>/dev/null
  [ ! -f "$gdm.luma-gate" ] || mv -f "$gdm.luma-gate" "$gdm"
  umount /etc/os-release 2>/dev/null
  rm -rf "$dropin" "/var/lib/luma-hold/$uid.off" "/var/lib/luma-hold/$uid.on" "/var/lib/luma-hold/$uid".failed-* /tmp/luma-gate-tried "/var/lib/AccountsService/users/$user" /run/luma-gate-os-release /run/luma-gate-start
  systemctl daemon-reload
  loginctl terminate-user "$user" 2>/dev/null; sleep 2; userdel -r "$user" 2>/dev/null
  systemctl start gdm.service
}
trap cleanup EXIT

useradd -m "$user" && uid=$(id -u "$user") || { emit gate-account fail "useradd $user failed"; exit 1; }
mkdir -p "/home/$user/.local/state/luma-setup"; : > "/home/$user/.config/gnome-initial-setup-done" 2>/dev/null; chown -R "$user:" "/home/$user"
cp -a "$gdm" "$gdm.luma-gate"
# gdm_signs_in Automatic|Timed: at once, or from the login screen after it has been there for some seconds
gdm_signs_in() {
  python3 - "$gdm.luma-gate" "$gdm" "$user" "$1" <<'P'
import configparser, sys
c = configparser.ConfigParser(); c.optionxform = str; c.read(sys.argv[1])
if not c.has_section("daemon"): c.add_section("daemon")
c["daemon"].update({f"{sys.argv[4]}LoginEnable": "True", f"{sys.argv[4]}Login": sys.argv[3]})
if sys.argv[4] == "Timed": c["daemon"].update(TimedLoginDelay="5", AutomaticLoginEnable="False")
c.write(open(sys.argv[2], "w"), space_around_delimiters=False)
P
}
gdm_signs_in Automatic

me() { systemd-run --user -M "$user@" --wait --pipe --quiet --collect "$@" 2>&1; }
shell() { me busctl --user get-property org.gnome.Shell /org/gnome/Shell org.gnome.Shell ShellVersion | grep -q '^s '; }
within() { local n=$1; shift; while ! "$@"; do n=$((n - 1)); [ "$n" -gt 0 ] || return 1; sleep 1; done; }
# sign_in: a new sign-in, until a Shell answers; what it is on stands in $on, how long it took in $took (tenths)
sign_in() {
  systemctl stop gdm.service; loginctl terminate-user "$user" 2>/dev/null
  [ -e "/var/lib/systemd/linger/$user" ] || within 20 eval '! systemctl is-active --quiet user@'"$uid"'.service'
  local t; t=$(date +%s%N); systemctl start gdm.service
  if within 90 shell; then took=$((($(date +%s%N) - t) / 100000000)); else took=900; fi
  sleep 3
  on=$(cat "/run/user/$uid/luma-hold-not" 2>/dev/null) || { grep -qsx "uid	$uid" /run/luma-swap/seat && on=held || on=unknown; }
}
counted() { local n; n=$(grep -c . "/home/$user/.local/state/luma-hold-failed" 2>/dev/null); echo "${n:-0}"; }
now() { runuser -u "$user" -- "$lib/swapd" now 2>&1 | cut -d' ' -f2; }

chosen() { sed -n 's/^Session=//p' "/var/lib/AccountsService/users/$user"; }
# what runs of the login screen, or of the picture while the computer starts
rest() { ps -eo user:40=,comm= | awk '$1 ~ /^gdm/ || $2 == "plymouthd" { print $2 }' | sort -u | tr '\n' ' ' | sed 's/ $//'; }
# the Shell is there again after $old fell, or the sign-in is over
again() {
  [ -e /run/luma-swap/seat ] || return 0
  local new; new=$(pgrep -u "$user" -x gnome-shell | head -n 1)
  [ -n "$new" ] && [ "$new" != "$old" ] && [ "$(now)" = prairie ]
}

sign_in; held=$took
check first-sign-in-held held "$on" "$(journalctl -b -u luma-swapd --no-pager -o cat | tail -n 4)"
check status-says-so 'on in use now' "$(me luma-hold status | tr '\n' ' ' | sed 's/ $//')"

if [ "$on" = held ]; then
  me systemd-run --user --unit=luma-gate-app gnome-text-editor --new-window >/dev/null
  pid() { me systemctl --user show luma-gate-app.service -p MainPID --value | tr -d '\r\n'; }
  shown() { "$lib/swapd" status | grep '^win ' | grep -c ' shown '; }
  within 30 eval '[ "$(shown)" -ge 1 ]' || true
  app=$(pid); session=$(loginctl show-user "$user" -p Display --value)
  bus=(busctl --system --json=short call org.projectluma.ModTransactions1 /org/projectluma/ModTransactions1 org.projectluma.ModTransactions1)
  for mod in "${mods[@]}"; do
    name=${mod/#kde-plasma/kde}
    if ! got=$(me "${bus[@]}" SetDesktop sbb "$mod" true false); then
      emit "change-to-$name" skip "this desktop can't be had here: $got"; continue
    fi
    within 600 eval '! me "${bus[@]}" GetBuiltinTransaction | grep -q "running"' || true
    ran=$(runuser -u "$user" -- "$lib/swapd" to "$name" 2>&1); sleep 4
    check "change-to-$name" "$name $app $session" "$(now) $(pid) $(loginctl show-user "$user" -p Display --value)" "$ran"
    if [ "$(shown)" -ge 1 ]; then emit "app-in-$name" pass 'its window is there'; else emit "app-in-$name" fail 'its window is not there'; fi
    ran=$(runuser -u "$user" -- "$lib/swapd" to prairie 2>&1); sleep 4
    check "back-from-$name" "prairie $app $session" "$(now) $(pid) $(loginctl show-user "$user" -p Display --value)" "$ran"
    # chosen, and then it doesn't start: Prairie comes in its place, and the choice stays the person's; after two
    # sign-ins it isn't tried any more, until the person changes to it again
    runuser -u "$user" -- "$lib/swapd" to "$name" >/dev/null 2>&1; sleep 4
    entry=$(sed -n 's/^entry //p' "/usr/share/luma/desktops/$name/conf")
    printf '#!/bin/sh\necho >> /tmp/luma-gate-tried\nexit 1\n' > /run/luma-gate-start; rm -f /tmp/luma-gate-tried; chmod 755 /run/luma-gate-start
    mount --bind /run/luma-gate-start "/usr/share/luma/desktops/$name/start"; sign_in
    check "$name-does-not-start" "held prairie $entry" "$on $(now) $(chosen)" "$(journalctl -b -u luma-swapd --no-pager -o cat | tail -n 4)"
    sign_in; sign_in
    check "$name-is-left-out" "held prairie $entry 2 0" "$on $(now) $(chosen) $(grep -c '' /tmp/luma-gate-tried) $(counted)"
    umount "/usr/share/luma/desktops/$name/start"; sign_in; check "$name-stays-left-out" "held prairie $entry" "$on $(now) $(chosen)"
    runuser -u "$user" -- "$lib/swapd" to "$name" >/dev/null 2>&1; sleep 4
    sign_in; check "$name-is-tried-again" "held $name $entry" "$on $(now) $(chosen)"
    runuser -u "$user" -- "$lib/swapd" to prairie >/dev/null 2>&1; sleep 4
  done
fi

# from the login screen: GDM hears that the session is there, and nothing of it or of the start's picture stays behind
gdm_signs_in Timed; sign_in
within 20 eval '[ -z "$(rest)" ]' || true
check from-the-login-screen held "$on"
check nothing-behind-the-desktop '' "$(rest)" "$(journalctl -b -o cat --no-pager | grep 'GDM did not take')"
gdm_signs_in Automatic

# a sign-in without this computer's screen: the usual session, and no fault, however often
if [ -e /usr/lib/systemd/system/gnome-headless-session@.service ]; then
  for try in 1 2; do
    systemctl stop gdm.service; loginctl terminate-user "$user" 2>/dev/null; within 20 eval '! systemctl is-active --quiet user@'"$uid"'.service'
    rm -f "$gdm"; cp -a "$gdm.luma-gate" "$gdm" # nobody signs in at the screen meanwhile
    systemctl start gdm.service "gnome-headless-session@$user.service"; within 60 shell; sleep 3
    check "remote-sign-in-$try" 'elsewhere 0' "$(cat "/run/user/$uid/luma-hold-not" 2>/dev/null) $(counted)"
    systemctl stop "gnome-headless-session@$user.service"
  done
  gdm_signs_in Automatic; sign_in; check held-after-remote-ones held "$on"
else
  emit remote-sign-in skip 'no gnome-headless-session here'
fi

# a Shell that falls again and again brings the login screen; the third sign-in is the usual one
for try in 1 2; do
  sign_in; [ "$on" = held ] || break
  for _ in $(seq 8); do
    old=$(pgrep -u "$user" -x gnome-shell | head -n 1); [ -z "$old" ] || kill -SEGV "$old"
    within 40 again; [ -e /run/luma-swap/seat ] || break
  done
  if [ -e /run/luma-swap/seat ]; then emit "falls-again-and-again-$try" fail 'the sign-in goes on after 8 falls'
  else check "falls-again-and-again-$try" "$try" "$(counted)"; fi
done
sign_in; check then-the-usual-session left-out "$on"
luma-hold on "$user" >/dev/null; sign_in; check held-when-switched-on-again held "$on"

# the controller stands still right after it said that it is there: the usual session after a minute, and it stays when
# the controller goes on
(
  for _ in $(seq 1200); do ! pgrep -u "$user" -f 'swapd login' >/dev/null || break; sleep 0.1; done
  sleep 0.2; systemctl kill --kill-whom=main --signal=STOP luma-swapd.service
) &
sign_in; wait "$!"; check controller-stands-still failed "$on"
if [ "$took" -le 800 ]; then emit controller-stands-still-in-time pass "$took tenths of a second"
else emit controller-stands-still-in-time fail "$took tenths of a second"; fi
systemctl kill --kill-whom=main --signal=CONT luma-swapd.service; sleep 15
session=$(loginctl show-user "$user" -p Display --value)
check usual-session-stays "there tty$(loginctl show-session "$session" -p VTNr --value) 0" \
  "$(shell && echo there) $(cat /sys/class/tty/tty0/active) $(systemctl list-units --plain --no-legend "luma-desktop-$uid-*" | grep -c .)"
luma-hold on "$user" >/dev/null

# the person's service manager is older than the sign-in (an ssh session), and the hold was ended by force: the usual
# session finds its own units
unit=/run/user/$uid/systemd/user/org.gnome.Shell@user.service.d/zz-luma-swap.conf
units() { if [ -e "$unit" ]; then echo changed; else echo own; fi; }
loginctl enable-linger "$user"; sign_in; before=$on
systemctl stop luma-swapd.service gdm.service "luma-desktop-$uid-*" "luma-hold@$uid.socket" "luma-hold@$uid.service"; there=$(units)
systemctl start luma-swapd.service; luma-hold off "$user" >/dev/null; sign_in
check off-with-a-manager-that-stayed 'held changed off own' "$before $there $on $(units)"
luma-hold on "$user" >/dev/null; sign_in; check on-with-a-manager-that-stayed held "$on"
loginctl disable-linger "$user"

# ways back; each is a sign-in of its own
luma-hold off "$user" >/dev/null; sign_in; usual=$took
check off-is-the-usual-session off "$on"; sign_in; check off-stays-off off "$on"
luma-hold on "$user" >/dev/null
mkdir -p "$dropin"; printf '[Service]\nExecStart=\nExecStart=/usr/bin/sleep 600\nType=exec\nWatchdogSec=0\n' > "$dropin/gate.conf"; systemctl daemon-reload
sign_in; check hold-that-hangs failed "$on"
if [ "$took" -le $((usual + 25)) ]; then emit hold-that-hangs-in-time pass "$took tenths of a second, $usual without the hold, $held on it"
else emit hold-that-hangs-in-time fail "$took tenths of a second, $usual without the hold"; fi
printf '[Service]\nExecStart=\nExecStart=/usr/bin/false\n' > "$dropin/gate.conf"; systemctl daemon-reload
sign_in; check hold-that-fails failed "$on"; sign_in; check twice-is-enough left-out "$on"
rm -rf "$dropin"; systemctl daemon-reload; sign_in; check left-out-until-an-update left-out "$on"
sed "s/^OSTREE_VERSION=.*/OSTREE_VERSION='gate.1'/" /etc/os-release > /run/luma-gate-os-release; grep -q gate.1 /run/luma-gate-os-release || echo "OSTREE_VERSION='gate.1'" >> /run/luma-gate-os-release
mount --bind /run/luma-gate-os-release /etc/os-release; sign_in; check tried-again-with-the-next-version held "$on"
exit "$failed"
