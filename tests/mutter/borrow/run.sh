#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Borrowed windows (patches/mutter 0073) in a real GNOME Shell: every way a borrowed window can
# end, each followed by another application opening. The Shell keeps its own count of the windows
# of an application and relies on notify::skip-taskbar coming exactly when the value changes; a
# count that goes wrong ends the Shell, and the whole session with it, later. mutter:borrow has
# no Shell and cannot see that. Headless; needs Fedora 44 with gnome-shell, the Mutter under
# test, gtk4, python3-gobject, gcc, wayland-devel, mesa-libEGL-devel, mesa-libGLES-devel,
# dbus-daemon, pipewire, wireplumber, pipewire-gstreamer and a running system bus.
#
#   run.sh OUTDIR PROTOCOL_XML
#
# The exit status is the number of failures.
set -uo pipefail
out=$(realpath -m "$1"); xml=$(realpath "$2"); here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd); mkdir -p "$out"; cd "$out" || exit 1
if [ -n "${CTL:-}" ]; then cp "$CTL" ctl || exit 1; else # built elsewhere, for an image without a compiler
  wayland-scanner client-header "$xml" borrow.h && wayland-scanner private-code "$xml" borrow.c || exit 1
  gcc -O1 -w -I. -o ctl "$here/ctl.c" borrow.c $(pkg-config --cflags --libs wayland-client egl glesv2) || exit 1
fi
XDG_RUNTIME_DIR=$(mktemp -d); export XDG_RUNTIME_DIR XDG_DATA_HOME="$out/data" GSETTINGS_BACKEND=memory GTK_A11Y=none LIBGL_ALWAYS_SOFTWARE=1 GSK_RENDERER=cairo here
mkdir -p "$XDG_DATA_HOME/applications"
for n in a b c; do printf '[Desktop Entry]\nType=Application\nName=Borrow %s\nExec=true\n' $n >"$XDG_DATA_HOME/applications/org.example.borrow.$n.desktop"; done
exec dbus-run-session -- bash -c '
pipewire >/dev/null & wireplumber >/dev/null &
gnome-shell --headless --unsafe-mode --no-x11 --virtual-monitor 1280x800@60 --wayland-display wl-borrow >shell.log 2>&1 & shell=$!
trap "kill \$(jobs -p) 2>/dev/null" EXIT
for i in $(seq 100); do [ -S "$XDG_RUNTIME_DIR/wl-borrow" ] && break; sleep .1; done; sleep 4; export WAYLAND_DISPLAY=wl-borrow
E() { gdbus call --session -d org.gnome.Shell -o /org/gnome/Shell -m org.gnome.Shell.Eval "$1" | sed "s/^(true, .\"\\?//; s/\"\\?.)\$//"; }
fail=0; ok() { echo "PASS $1"; }; bad() { echo "FAIL $1  -- $2"; fail=$((fail + 1)); }
is() { [ "$2" = "$3" ] && ok "$1" || bad "$1" "got \"$2\", want \"$3\""; }
E "Main.overview.hide()" >/dev/null
state() { E "(() => { const a = imports.gi.Shell.AppSystem.get_default().lookup_app(\"org.example.borrow.$1.desktop\"); return [\"stopped\",\"starting\",\"running\"][a.state] + \" \" + a.get_n_windows(); })()"; }
running() { E "imports.gi.Shell.AppSystem.get_default().get_running().map(a => a.get_id()).filter(i => i.startsWith(\"org.example\")).sort().join()"; }
id() { E "global.get_window_actors().map(a => a.meta_window).find(w => w.get_title() === \"$1\")?.get_id() + \"\""; }
until_() { local i; for i in $(seq 40); do [ "$($2 $3)" = "$1" ] && return; sleep .1; done; }
alive() { kill -0 $shell && [ "$(E 1+1)" = 2 ]; }
open() { python3 "$here/app.py" org.example.borrow.$1 ${2:-} >app_$1.log & eval "app_$1=$!"; until_ "running ${3:-1}" state $1; sleep 1; }
one() { # NAME WINDOWS HOW [app argument [title of the window to take]]
  local name=$1 windows=$2 how=$3 extra=${4:-} title=${5:-org.example.borrow.a} log ctl
  log="ctl-$how-$extra.log"; open a "$extra" $windows; is "$name: before" "$(state a)" "running $windows"
  ./ctl $(id $title) 500 400 120 $([ $how = back ] && echo 2 || echo 60) $([ $how = viewer ] && echo close; [ $how = choose ] && echo choose 25; [ $how = another ] && echo choose 58) >"$log" & ctl=$!
  for i in $(seq 40); do grep -q ^borrowed "$log" && break; sleep .1; done; sleep 1
  grep -q ^borrowed "$log" && ok "$name: borrowed" || bad "$name: borrowed" "$(tail -1 $log)"
  case $how$extra in back*|*second) ;; *) is "$name: not running here meanwhile" "$(running)" "" ;; esac
  case $how in
    viewer) sleep 1.5; kill -TERM $app_a ;;
    killed) kill -9 $app_a ;;
    ended) kill -TERM $app_a ;;
    monitor) kill $monitor; sleep 1.5; kill -TERM $app_a ;;
    choose) sleep 3; is "$name: chosen" "$(cat app_a.log)" "chosen"; [ "$(grep -c "kind 2" "$log")" = 1 ] && ok "$name: the menu came along" || bad "$name: the menu came along" "$(cat $log | head -c 300)"
      open b; kill $app_b; wait $app_b; kill -9 $ctl; until_ "running 1" state a; is "$name: back" "$(state a)" "running 1"; kill -TERM $app_a ;;
    another) sleep 3.5; is "$name: the new window came along" "$(grep -c "kind 0" "$log")" 2
      kill -9 $ctl; until_ "running 2" state a; is "$name: back" "$(state a)" "running 2"; kill -TERM $app_a ;;
    part) kill -USR1 $app_a; sleep 1; [ $extra = second ] && is "$name: the rest runs on" "$(state a)" "running 1"
      open b; kill $app_b; wait $app_b; kill -9 $ctl; until_ "running 1" state a; is "$name: back" "$(state a)" "running 1"; kill -TERM $app_a ;;
    daemon|back) [ $how = daemon ] && kill -9 $ctl || wait $ctl
      until_ "running $windows" state a; is "$name: back" "$(state a)" "running $windows"
      if [ -n "$extra" ] && [ $extra != menu ]; then kill -USR1 $app_a; until_ "running 1" state a; is "$name: a window less" "$(state a)" "running 1"; fi
      kill -TERM $app_a ;;
  esac
  wait $app_a; kill $ctl; sleep .5
  is "$name: stopped" "$(state a)" "stopped 0"
  open b; open c; is "$name: two other applications" "$(running)" "org.example.borrow.b.desktop,org.example.borrow.c.desktop"
  kill $app_b; wait $app_b; until_ "stopped 0" state b; kill $app_c; wait $app_c; until_ "stopped 0" state c
  is "$name: and nothing afterwards" "$(running)" ""
  open a; is "$name: the same application again" "$(running) $(state a)" "org.example.borrow.a.desktop running 1"
  kill $app_a; wait $app_a; until_ "stopped 0" state a
  alive && ok "$name: the Shell lives" || { bad "$name: the Shell lives" "$(wait $shell; echo status $?)"; echo "$fail failed"; exit $fail; }
}
for how in viewer killed ended daemon back; do one "$how" 1 $how; done
for how in part viewer killed daemon back; do one "$how with a dialog" 2 $how dialog; done
for how in part viewer killed daemon back; do one "$how with a second window" 2 $how second second; done
for how in killed daemon back; do one "$how with a menu" 2 $how menu; done
one "an item of a menu" 1 choose
one "a menu opens a window" 1 another
python3 "$here/monitor.py" >/dev/null & monitor=$!; sleep 3
is "a second monitor" "$(E "global.display.get_n_monitors()")" 2
one "a monitor goes away" 1 monitor
grep -iE "gnome-shell.*(CRITICAL|assert)|borrow:" shell.log | sort | uniq -c | head -5
echo "$fail failed"; exit $fail' 2>errors.log
