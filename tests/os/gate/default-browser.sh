#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
#
# Release gate checks: Viola (a signed Flatpak; luma-viola-host in the image) is Luma's
# built-in default web browser. Run as root inside a disposable VM installed
# from the candidate image or from a nightly medium. Needs no display and no
# network. Prints one JSON line per check ({"check", "result":
# "pass"|"fail"|"skip", "detail"}) and exits 1 if any check failed. The
# throwaway accounts it creates are removed again.
#
#   default-browser.sh
#
# Every check runs as a fresh account that never chose a browser, in the
# environment its GNOME session would have: XDG_CURRENT_DESKTOP=GNOME plus
# what systemd's environment.d generators give a user session (the launcher
# policy's XDG_DATA_DIRS and DCONF_PROFILE).
#
# Native-only deployments keep the hidden canonical MIME identity and visible
# native alias. On Luma OS the immutable signed role instead makes the canonical
# desktop the visible launcher, default dock favorite and GTK application ID.
# Invalid ownership cannot silently fall back to the native profile.
set -uo pipefail
default_id=com.rhyme.viola.desktop
launcher_id=viola-browser.desktop
wm_class=com.rhyme.viola
# A malformed immutable role is a failure, never a native fallback.
if ! browser_role=$(python3 -c "from luma_installer.native_app_roles import required; print('signed' if required('com.rhyme.viola') else 'native')"); then
  printf '%s\n' '{"check":"browser-ownership","result":"fail","detail":"invalid immutable browser role"}'
  exit 1
fi
if [ "$browser_role" = signed ]; then
  launcher_id=com.rhyme.viola.desktop
  wm_class=com.rhyme.viola
fi

user=luma-gate-browser
chooser=luma-gate-browser-chose
failed=0
work=$(mktemp -d /var/tmp/luma-gate-browser.XXXXXX)
chmod 0755 "$work"

emit() {
  python3 -c 'import json, sys; print(json.dumps({"check": sys.argv[1], "result": sys.argv[2], "detail": sys.argv[3][-600:]}))' "$1" "$2" "$3"
  [ "$2" = fail ] && failed=1
  return 0
}
cleanup() {
  for u in "$user" "$chooser"; do
    pkill -KILL -u "$u" >/dev/null 2>&1 || true
  done
  sleep 1
  for u in "$user" "$chooser"; do
    userdel -r "$u" >/dev/null 2>&1 || true
  done
  rm -rf "$work"
}
trap cleanup EXIT

if ! rpm -q luma-viola-host >/dev/null 2>&1; then
  emit viola-installed fail 'luma-viola-host is not installed'
  exit 1
fi
emit viola-installed pass "$(rpm -q luma-viola-host)"
# One engine on the computer: the signed Flatpak's.
if [ -e /opt/viola ] || [ -e /usr/bin/viola-browser-stable ]; then
  emit viola-one-engine fail 'the image carries an engine of its own'
else
  emit viola-one-engine pass 'no engine in the image'
fi

engine=$(flatpak info --system --show-location com.rhyme.viola 2>/dev/null)/files/lib/viola/browser/chrome
if [ -f "$engine" ]; then emit viola-flatpak-engine pass "$(sha256sum "$engine" | cut -c1-16)"
else emit viola-flatpak-engine fail 'no system Viola Flatpak'; exit 1; fi

# session_env USER: the environment a GNOME session of USER starts apps with.
session_env() {
  local u=$1 home runtime line gen
  home=$(getent passwd "$u" | cut -d: -f6)
  runtime="$work/run-$u"
  install -d -m 0700 -o "$u" -g "$u" "$runtime"
  env_lines=("HOME=$home" "USER=$u" "LOGNAME=$u" "PATH=/usr/local/bin:/usr/bin:/bin"
             "XDG_CURRENT_DESKTOP=GNOME" "XDG_SESSION_DESKTOP=gnome" "XDG_SESSION_TYPE=wayland"
             "XDG_RUNTIME_DIR=$runtime" "DBUS_SESSION_BUS_ADDRESS=unix:path=$runtime/no-session-bus")
  for gen in /usr/lib/systemd/user-environment-generators/*; do
    [ -x "$gen" ] || continue
    while IFS= read -r line; do
      case $line in [A-Za-z_]*=*) env_lines+=("$line") ;; esac
    done < <(cd /tmp && runuser -u "$u" -- env -i "${env_lines[@]}" "$gen" 2>/dev/null)
  done
}
as_session() {
  # as_session USER COMMAND...: run COMMAND in USER's session environment.
  local u=$1
  shift
  session_env "$u"
  (cd /tmp && runuser -u "$u" -- env -i "${env_lines[@]}" "$@")
}

useradd -m "$user" || { emit fresh-account fail "useradd $user failed"; exit 1; }
home=$(getent passwd "$user" | cut -d: -f6)
if [ -e "$home/.config/mimeapps.list" ] || [ -e "$home/.local/share/applications/mimeapps.list" ]; then
  emit fresh-account fail 'a new account already carries a personal mimeapps.list'
else
  emit fresh-account pass "$user has no personal browser choice"
fi

# 1. xdg-settings, as Viola itself asks.
out=$(as_session "$user" xdg-settings get default-web-browser 2>&1)
if [ "$out" = "$default_id" ]; then emit xdg-settings-default-web-browser pass "$out"
else emit xdg-settings-default-web-browser fail "expected $default_id, got: $out"; fi
out=$(as_session "$user" xdg-settings check default-web-browser "$default_id" 2>&1)
if [ "$out" = yes ]; then emit viola-sees-itself-default pass "xdg-settings check default-web-browser $default_id: yes"
else emit viola-sees-itself-default fail "xdg-settings check default-web-browser $default_id: $out"; fi

# 2. gio, for every web type the image maps.
bad=
for type in x-scheme-handler/https x-scheme-handler/http text/html application/xhtml+xml; do
  got=$(as_session "$user" gio mime "$type" 2>&1 | sed -n 's/^Default application for .*: //p' | head -n 1)
  [ "$got" = "$default_id" ] || bad="$bad $type=${got:-none}"
done
if [ -z "$bad" ]; then emit gio-mime-web-types pass "https, http, text/html and application/xhtml+xml default to $default_id"
else emit gio-mime-web-types fail "not $default_id:$bad"; fi

# 3. Exactly one visible Viola launcher, and the dock shows it.
launchers=$(as_session "$user" python3 -W ignore -c '
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio
hits = []
for app in Gio.AppInfo.get_all():
    ident = (app.get_id() or "") + " " + (app.get_executable() or "") + " " + (app.get_name() or "")
    if "viola" in ident.lower() and app.should_show():
        hits.append(app.get_id())
print(" ".join(sorted(hits)))
' 2>"$work/launchers.err" || tail -n 2 "$work/launchers.err")
if [ "$launchers" = "$launcher_id" ]; then emit single-visible-launcher pass "$launchers"
else emit single-visible-launcher fail "visible Viola launchers: ${launchers:-none}"; fi

favorites=$(as_session "$user" dconf read /org/gnome/shell/favorite-apps 2>&1)
case $favorites in
  *"'$launcher_id'"*) emit dock-favorite pass "favorite-apps carries $launcher_id" ;;
  *) emit dock-favorite fail "favorite-apps: ${favorites:-unset}" ;;
esac
# GNOME Shell's own rule (shell-app-system.c scan_startup_wm_class_to_id):
# which desktop id owns Viola's window class. It must be the dock launcher, or
# a running Viola shows as a second dock icon.
owner=$(as_session "$user" python3 -W ignore -c '
import sys
import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio
table, no_show = {}, set()
for info in Gio.AppInfo.get_all():
    ident = info.get_id()
    get_wm_class = getattr(info, "get_startup_wm_class", None)
    wm_class = get_wm_class() if get_wm_class else None
    if wm_class is None:
        continue
    show = info.should_show()
    if not show:
        no_show.add(ident)
    old = table.get(wm_class)
    if old and ident.removesuffix(".desktop") == wm_class:
        old = None
    if old and show and old in no_show:
        old = None
    if not old:
        table[wm_class] = ident
owner = table.get(sys.argv[1])
if owner is None:
    direct = Gio.DesktopAppInfo.new(sys.argv[1] + ".desktop")
    owner = direct.get_id() if direct and direct.should_show() else "none"
print(owner)
' "$wm_class" 2>"$work/owner.err" || tail -n 2 "$work/owner.err")
if [ "$owner" = "$launcher_id" ]; then emit window-matches-dock-launcher pass "window class $wm_class belongs to $owner"
else emit window-matches-dock-launcher fail "window class $wm_class belongs to $owner, not $launcher_id"; fi

# 4. Viola renders a page headless (DevTools: the page title only changes once
#    the renderer has parsed the document).
profile="$home/viola-gate-profile"
token="luma-gate-rendered-$$"
as_session "$user" timeout 90 "$engine" --headless=new --disable-gpu --no-first-run \
  --user-data-dir="$profile" --remote-debugging-port=0 \
  "data:text/html,<title>$token</title><p>Luma</p>" >"$work/viola-headless.log" 2>&1 &
viola_pid=$!
rendered=
for _ in $(seq 60); do
  port=$(head -n 1 "$profile/DevToolsActivePort" 2>/dev/null)
  if [ -n "$port" ] && curl -fsS --max-time 3 "http://127.0.0.1:$port/json/list" 2>/dev/null | grep -Fq "\"title\": \"$token\""; then
    rendered=1
    break
  fi
  sleep 1
done
pkill -KILL -u "$user" >/dev/null 2>&1 || true
wait "$viola_pid" 2>/dev/null
if [ -n "$rendered" ]; then emit viola-renders-headless pass "an unprivileged account's Viola rendered a page (DevTools port $port)"
else emit viola-renders-headless fail "no rendered page within 60s: $(grep -v -e dbus -e gcm "$work/viola-headless.log" | tail -n 4)"; fi

# 5. Clicks, touch, pen and keys reach frames from other sites (sign-in,
#    payment, maps) at every display scale. The first-boot machine runs the
#    same engine, so the fresh stage proves it once.
if [ ! -e /run/luma-gate-first-boot-setup ]; then
  install -m 0644 "$(dirname "$0")/viola-frame-input.py" "$work/viola-frame-input.py"
  if ! as_session "$user" timeout 900 python3 "$work/viola-frame-input.py" --engine "$engine"; then
    failed=1
  fi
fi

# Signed desktop launch needs a real session bus, compositor and window. A
# Flatpak launcher connecting to a synthetic socket cannot qualify a browser.
if [ "$browser_role" = signed ]; then
  if ! bash "$(dirname "$0")/browser-opens.sh"; then
    failed=1
  fi
else
  emit xdg-open-https-launches-viola skip 'a system without the signed role has no browser of its own'
fi

# 7. A person's own choice wins over the image default.
useradd -m "$chooser" || emit personal-choice-kept fail "useradd $chooser failed"
chooser_home=$(getent passwd "$chooser" | cut -d: -f6)
install -d -o "$chooser" -g "$chooser" "$chooser_home/.config" "$chooser_home/.local/share/applications"
printf '[Desktop Entry]\nType=Application\nName=Other Browser\nExec=/usr/bin/true %%u\nMimeType=x-scheme-handler/http;x-scheme-handler/https;text/html;\n' \
  >"$chooser_home/.local/share/applications/luma-gate-other-browser.desktop"
printf '[Default Applications]\nx-scheme-handler/http=luma-gate-other-browser.desktop\nx-scheme-handler/https=luma-gate-other-browser.desktop\ntext/html=luma-gate-other-browser.desktop\n' \
  >"$chooser_home/.config/mimeapps.list"
chown -R "$chooser:$chooser" "$chooser_home/.config" "$chooser_home/.local"
out=$(as_session "$chooser" xdg-settings get default-web-browser 2>&1)
if [ "$out" = luma-gate-other-browser.desktop ]; then emit personal-choice-kept pass "an account that chose another browser keeps it"
else emit personal-choice-kept fail "an account that chose another browser gets: $out"; fi

exit "$failed"
