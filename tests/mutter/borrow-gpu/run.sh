#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# DMA-BUFs of a borrowed window (patches/mutter 0071) on a real GPU. mutter:borrow proves the
# logic with vgem; only a GPU shows tiled and compressed modifiers imported by another process,
# fences of a real driver, and what a frame costs. GNOME Shell runs headless in a session of its
# own on the render node: no screen, keyboard or login of the machine is involved. Needs Fedora 44
# with gnome-shell, the Mutter under test, gtk4-devel-tools (gtk4-demo), gcc, wayland-devel,
# mesa-libEGL-devel, mesa-libGLES-devel, cmp. Not as root.
#
#   run.sh OUTDIR PROTOCOL_XML
#
# Exit status: number of failures. Look at OUTDIR/*.ppm: dmabuf.ppm and copy.ppm are the same window.
set -uo pipefail
out=$(realpath -m "$1"); xml=$(realpath "$2"); here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd); mkdir -p "$out"; cd "$out"
wayland-scanner client-header "$xml" borrow.h && wayland-scanner private-code "$xml" borrow.c || exit 1
gcc -O1 -w -I. -o ctl "$here/ctl.c" borrow.c $(pkg-config --cflags --libs wayland-client egl glesv2) || exit 1
export XDG_RUNTIME_DIR=$(mktemp -d) GSETTINGS_BACKEND=memory GTK_A11Y=none out; chmod 700 "$XDG_RUNTIME_DIR"
exec dbus-run-session -- bash -c '
gnome-shell --headless --unsafe-mode --no-x11 --virtual-monitor 1920x1080@60 --wayland-display wl-gpu >shell.log 2>&1 & shell=$!
trap "kill $shell" EXIT
for i in $(seq 100); do [ -S "$XDG_RUNTIME_DIR/wl-gpu" ] && break; sleep .1; done; sleep 4; export WAYLAND_DISPLAY=wl-gpu
grep -i "Created gbm renderer\|surfaceless renderer" shell.log
E() { gdbus call --session -d org.gnome.Shell -o /org/gnome/Shell -m org.gnome.Shell.Eval "$1"; }
fail=0; check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=$((fail + 1)); fi; }
for renderer in vulkan ngl; do
  GSK_RENDERER=$renderer gtk4-demo --run=gears >app-$renderer.log 2>&1 & app=$!; sleep 4
  id=$(E "global.get_window_actors().map(a=>a.meta_window).filter(w=>w.get_window_type()===0).map(w=>w.get_id()+\"\").join()" | grep -oE "[0-9]{3,}" | head -1)
  cpu() { awk "{print \$14+\$15}" /proc/$shell/stat; }
  c0=$(cpu); ./ctl "$id" 1200 800 120 6 dmabuf ppm dmabuf-$renderer.ppm >dmabuf-$renderer.txt; c1=$(cpu)
  ./ctl "$id" 1200 800 120 6 ppm copy-$renderer.ppm >copy-$renderer.txt; c2=$(cpu)
  ./ctl "$id" 1200 800 120 3 dmabuf refuse >refuse-$renderer.txt
  grep "modifier\|total\|importer" dmabuf-$renderer.txt | sort -u | head -8
  echo "$renderer: compositor CPU in 6 s: DMA-BUF $((c1 - c0))0 ms, copy $((c2 - c1))0 ms"
  check "$renderer sends DMA-BUFs" "grep -q \"^dmabuf\" dmabuf-$renderer.txt"
  check "$renderer imports every one" "grep -q \" 0 imports failed\" dmabuf-$renderer.txt && ! grep -q \" 0 imported\" dmabuf-$renderer.txt"
  check "$renderer keeps its pace (over 300 pictures in 6 s)" "[ \$(sed -nE \"s/.* ([0-9]+) attaches.*/\\1/p\" dmabuf-$renderer.txt) -gt 300 ]"
  check "$renderer copies after refuse_buffer" "grep -q ^shm refuse-$renderer.txt"
  check "$renderer goes on afterwards" "kill -0 $app"
  kill $app; wait $app 2>/dev/null
done
check "no complaints from Mutter" "! grep -i \"borrow:\|gl error\|assertion\|sync point\" shell.log"
exit $fail'
