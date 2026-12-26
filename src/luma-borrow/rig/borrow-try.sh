#!/bin/bash
# Windows from one computer on another: test packages on two real computers (docs/borrow).
#   sudo ./borrow-try.sh check      looks, changes nothing
#   sudo ./borrow-try.sh install    the packages, then restart
#   sudo ./borrow-try.sh verify     after the restart: is everything there and does the rest work as before
#   sudo ./borrow-try.sh undo       before or after the restart: everything back; it says whether to restart and run it once more
# It lies beside the RPMs, SHA256SUMS and made-for. "install" changes nothing before every check has passed.
set -u
H=$(cd "$(dirname "$0")" && pwd); STATE=/var/lib/luma-borrow-try
# The version the packages were made for and proven on; build.sh writes this file for each CPU.
. "$(cd "$(dirname "$0")" && pwd)/made-for"   # ARCH VERSION BASE
# Layered packages that are known and stay as they are.
KNOWN="kernel-zenbook-a16 kernel-surface-pro12 luma-qcom-laptop-audio"
say() { printf '%s\n' "$*"; }
no() { say "STOP: $*"; say "Nothing was changed."; exit 1; }
[ "$(id -u)" = 0 ] || no "run it with sudo"
J() { rpm-ostree status --json | python3 -c "import json,sys; d=json.load(sys.stdin)['deployments']; b=next(x for x in d if x['booted']); $1"; }
NEW() { for f in "$H"/*.rpm; do rpm -qp --qf '%{NAME}\n' "$f" 2>/dev/null; done; }

checks() {
  [ "$(uname -m)" = "$ARCH" ] || no "these packages are for $ARCH, this is $(uname -m)"
  (cd "$H" && sha256sum --quiet -c SHA256SUMS) || no "a package is damaged or missing"
  [ "$(ls "$H"/*.rpm | wc -l)" = "$(grep -c . "$H/SHA256SUMS")" ] || no "there are packages here that SHA256SUMS doesn't name"
  local v; v=$(J "print(b.get('base-version') or b.get('version'), b.get('base-checksum') or b['checksum'])")
  [ "$v" = "$VERSION $BASE" ] || no "made for $VERSION, this computer runs $v"
  J "sys.exit(0 if b is d[0] and not b.get('staged') else 1)" || no "a restart into another version is waiting; restart first"
  J "sys.exit(1 if d and any(x.get('staged') for x in d) else 0)" || no "an update is waiting for a restart; restart first"
  local more; more=$(J "
known='$KNOWN'.split()
import re
def name(n): return re.sub(r'-[^-]+-[^-]+$', '', n)
out=['package '+p for p in b.get('requested-packages', []) if p not in known]
out+=['local package '+p for p in b.get('requested-local-packages', []) if name(p) not in known]
for k in ('requested-local-fileoverride-packages','requested-base-local-replacements','base-local-replacements','base-remote-replacements'):
    v=b.get(k) or []
    out+=[k+' '+str(p) for p in v]
out+=['removed '+str(p) for p in b.get('requested-base-removals') or [] if not str(p).startswith('kernel')]
print('; '.join(out))")
  [ -z "$more" ] || no "changes to the system that this wasn't made for: $more"
  [ "$(J "print(b.get('unlocked') or 'none')")" = none ] || no "/usr is unlocked here (a hotfix is running)"
  local free boot; free=$(df --output=avail -BM /sysroot | tail -1 | tr -dc 0-9); [ "$free" -ge 5120 ] || no "less than 5 GB free ($free MB)"
  boot=$(df --output=avail -BM /boot | tail -1 | tr -dc 0-9); [ "$boot" -ge 450 ] || no "less than 450 MB free in /boot ($boot MB)"
  local ac=1 cap=100 p; for p in /sys/class/power_supply/*; do [ -r "$p/type" ] || continue
    case $(cat "$p/type") in Battery) [ "$(cat "$p/scope" 2>/dev/null)" = Device ] || { cap=$(cat "$p/capacity" 2>/dev/null || echo 0); [ "$(cat "$p/status" 2>/dev/null)" != Discharging ] || ac=0; } ;; esac; done
  [ $ac = 1 ] || [ "$cap" -ge 40 ] || no "on battery with $cap %; plug it in"
  [ ! -e "$STATE" ] || no "it is installed already ($STATE)"
  ! systemctl is-active -q rpm-ostreed-automatic.service || no "an automatic update is running"
  [ "$(rpm-ostree status --json | python3 -c "import json,sys; print(json.load(sys.stdin).get('transaction') or '')")" = "" ] || no "another change to the system is running"
  # The base commit above says which versions are here; what is there already is replaced, the rest is new.
  local n old=() add=(); for f in "$H"/*.rpm; do n=$(rpm -qp --qf '%{NAME}' "$f" 2>/dev/null); if rpm -q "$n" >/dev/null 2>&1; then old+=("$f"); else add+=("$f"); fi; done
  REPLACE=("${old[@]}") ADD=("${add[@]}")
  say "Checks passed: $v, $free MB free, battery $cap %."
  say "Replaces: $(for f in "${old[@]}"; do rpm -qp --qf '%{NAME} ' "$f" 2>/dev/null; done)"; say "Adds: $(for f in "${add[@]}"; do rpm -qp --qf '%{NAME} ' "$f" 2>/dev/null; done)"
}

case "${1:-}" in
check) checks; say "Nothing was changed." ;;
install)
  checks
  # A trial run of the same change: it resolves, or nothing happens.
  a=(); for f in "${ADD[@]}"; do a+=(--install "$f"); done
  say "Trial run ..."; out=$(rpm-ostree override replace --dry-run "${REPLACE[@]}" "${a[@]}" 2>&1) || { say "$out" | tail -n 15; no "the packages don't fit"; }
  i=$(J "print(d.index(b))"); was=$(J "print(b.get('pinned', False))"); boot=$(J "print(b['checksum'])")
  mkdir -p "$STATE"; { echo "pinned_before=$was"; echo "deployment=$boot"; echo "features_dir=$([ -d /etc/luma/features.d ] && echo yes || echo no)"; } > "$STATE/state"
  systemctl --failed --no-legend --plain | awk '{print $1}' | sort > "$STATE/failed-before"
  undo_now() { rpm-ostree cleanup -p >/dev/null 2>&1; [ "$was" = True ] || ostree admin pin --unpin "$i" >/dev/null 2>&1; rm -rf "$STATE"; say "STOP: $1"; say "Everything is as it was."; exit 1; }
  [ "$was" = True ] || ostree admin pin "$i" || undo_now "the running version could not be pinned"
  say "Installing ..."; rpm-ostree override replace "${REPLACE[@]}" "${a[@]}" || undo_now "the installation failed"
  mkdir -p /etc/luma/features.d; touch /etc/luma/features.d/borrow || undo_now "the switch could not be set"
  say "Done. Restart now. The version that runs now stays in the start menu. Back: sudo $H/borrow-try.sh undo"
  ;;
verify)
  [ -e "$STATE" ] || no "it isn't installed"; bad=0; ok() { say "ok    $1"; }; ng() { say "WRONG $1"; bad=1; }
  t() { local w=$1; shift; if "$@" >/dev/null 2>&1; then ok "$w"; else ng "$w"; fi; }
  . "$STATE/state"
  for f in "$H"/*.rpm; do n=$(rpm -qp --qf '%{NEVRA}' "$f" 2>/dev/null); t "$n" rpm -q "$n"; done
  t "luma-borrowd belongs to its group and has setgid" test "$(stat -c '%a %U %G' /usr/libexec/luma-borrowd)" = "2755 root luma-borrow"
  t "SELinux enforcing" test "$(getenforce)" = Enforcing
  t "the version of before is still there and pinned" python3 -c "import json,subprocess,sys; d=json.loads(subprocess.check_output(['rpm-ostree','status','--json']))['deployments']; sys.exit(not any(x['checksum']=='$deployment' and x.get('pinned') for x in d))"
  new=$(comm -13 "$STATE/failed-before" <(systemctl --failed --no-legend --plain | awk '{print $1}' | sort)); t "no service failed that worked before${new:+: $new}" test -z "$new"
  u=$(loginctl list-sessions --no-legend | while read -r s uid _; do [ "$(loginctl show-session "$s" -p Type --value)" = wayland ] && [ "$(loginctl show-session "$s" -p Class --value)" = user ] && echo "$uid"; done | head -n 1)
  if [ -z "$u" ]; then ng "nobody is signed in: sign in, then run this again"; else
    as() { runuser -u "$(id -nu "$u")" -- env XDG_RUNTIME_DIR=/run/user/$u DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$u/bus "$@"; }
    t "the Shell runs" as gdbus call --session -d org.gnome.Shell -o /org/gnome/Shell -m org.freedesktop.DBus.Peer.Ping
    t "luma-borrowd runs" as systemctl --user is-active -q luma-borrowd
    prop() { as gdbus call --session -d org.projectluma.Borrow1 -o /org/projectluma/Borrow1 -m org.freedesktop.DBus.Properties.Get org.projectluma.Borrow1 "$1" 2>&1; }
    case $(prop Available) in *true*) ok "the compositor lets it" ;; *) ng "not available: $(prop Available | head -c 200)" ;; esac
    say "      devices: $(prop Devices | head -c 600)"
    as systemctl --user is-active -q luma-hop && ok "Hop's service runs" || say "note  Hop's service doesn't run: is Hop allowed in Settings?"
    f=$(as systemctl --user --failed --no-legend --plain | awk '{print $1}' | tr '\n' ' '); [ -z "$f" ] && ok "no user service failed" || say "note  user services that failed: $f"
  fi
  [ $bad = 0 ] && say "Everything is there." || { say "Something is wrong. Back: sudo $H/borrow-try.sh undo"; exit 1; } ;;
undo)
  [ -e "$STATE" ] || no "it isn't installed"; . "$STATE/state"
  [ "$(rpm-ostree status --json | python3 -c "import json,sys; print(json.load(sys.stdin).get('transaction') or '')")" = "" ] || no "a change to the system is running; wait for it, then run this again"
  names=$(NEW)
  # What of this is in the version that starts next: r replaced, a added.
  left() { rpm-ostree status --json | N="$names" python3 -c "
import json,os,re,sys
d=json.load(sys.stdin)['deployments']; x=d[0] if '$1'=='next' else next(y for y in d if y['booted']); names=os.environ['N'].split()
loc=[re.sub(r'-[^-]+-[^-]+$','',p) for p in x.get('requested-local-packages',[])]
rep=[p[0][1] for p in x.get('base-local-replacements') or []]
for n in names:
    if n in loc: print('a', n)
    elif n in rep: print('r', n)"; }
  rpm-ostree cleanup -p >/dev/null 2>&1
  if [ -n "$(left booted)" ]; then
    # The key of this device, in the keyring of whoever is signed in.
    loginctl list-sessions --no-legend | awk '{print $2}' | sort -u | while read -r uid; do [ "$uid" -ge 1000 ] 2>/dev/null && [ -S /run/user/$uid/bus ] || continue
      U="runuser -u $(id -nu "$uid") -- env XDG_RUNTIME_DIR=/run/user/$uid DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus"
      $U systemctl --user stop luma-borrowd 2>/dev/null; timeout 5 $U secret-tool clear xdg:schema org.projectluma.Borrow.DeviceKey key borrow-transport 2>/dev/null; done
    rep=() a=(); while read -r k n; do [ "$k" = r ] && rep+=("$n") || a+=(--uninstall "$n"); done < <(left booted)
    rpm-ostree override reset "${rep[@]}" "${a[@]}" || { say "STOP: undo failed. The version of before is in the start menu, or: sudo rpm-ostree rollback"; exit 1; }
  fi
  rm -f /etc/luma/features.d/borrow; [ "$features_dir" = yes ] || rmdir /etc/luma/features.d 2>/dev/null
  for h in $(getent passwd | awk -F: '$3>=1000 && $3<60000 {print $6}'); do rm -rf "$h/.local/state/luma-borrow"; done
  if [ -n "$(left booted)" ]; then say "Done. Restart now, then run this once more: it removes what can only go when it isn't running."; exit; fi
  # The version of before runs: away with the one that has the packages, and with the second copy of what runs. Only
  # those two, by number; what else is in the start menu isn't ours.
  [ "$pinned_before" = True ] || J "[print(n) for n,x in enumerate(d) if x.get('pinned') and x['checksum']=='$deployment']" | while read -r i; do ostree admin pin --unpin "$i" >/dev/null; done
  for _ in 1 2 3; do
    i=$(N="$names" J "
import os; names=set(os.environ['N'].split())
ours=lambda x: any(p[0][1] in names for p in x.get('base-local-replacements') or []) and any(p.startswith('luma-borrow-') for p in x.get('requested-local-packages') or [])
print(next((n for n,x in enumerate(d) if not x['booted'] and not x.get('pinned') and (ours(x) or x['checksum']=='$deployment')), ''))")
    [ -n "$i" ] || break; ostree admin undeploy "$i" >/dev/null || break
  done
  rm -rf "$STATE"; say "Everything is as it was. No restart needed." ;;
*) sed -n 2,8p "$0"; exit 2 ;;
esac
