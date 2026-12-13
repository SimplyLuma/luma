#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# A Flatpak LumaUI context with no talk-names learns Tablet through the
# Settings portal (ADR-058). Runs inside a Fedora container (run.sh) as root:
# (throwaway: it installs into /usr and /etc) a private session bus, Xvfb for
# the GTK backend, xdg-desktop-portal with Luma's gnome-portals.conf, the luma backend from this tree (bus-activated),
# a ShellState1 stub, and a probe Flatpak built twice (this tree / baseline).
#   SRC=<tree> BASELINE=<luma-context.c before the change> EVIDENCE=<dir>
set -euo pipefail
: "${SRC:?}" "${BASELINE:?}" "${EVIDENCE:?}"
here=$SRC/tests/integration/presentation-portal
work=$(mktemp -d)
export HOME=$work/home XDG_RUNTIME_DIR=$work/run XDG_CURRENT_DESKTOP=GNOME
mkdir -p "$HOME" && install -d -m 700 "$XDG_RUNTIME_DIR"
log() { printf '%s %s\n' "$(date -u +%T)" "$*" | tee -a "$EVIDENCE/session.log"; }

# -- The probe app: org.freedesktop.Platform, no finish-args at all ---------
app=$work/app
flatpak build-init "$app" org.projectluma.PresentationProbe org.freedesktop.Sdk//25.08 org.freedesktop.Platform//25.08 >/dev/null
mkdir -p "$app/files/src/new" "$app/files/src/old"
cp "$SRC/src/luma-platform/ui/"luma-context{.c,.h,-private.h} "$here/probe.c" "$here/shim/luma-ui-kit.h" "$app/files/src/new/"
cp "$BASELINE" "$app/files/src/old/luma-context.c"
cp "$SRC/src/luma-platform/ui/luma-context.h" "$here/probe.c" "$here/shim/luma-ui-kit.h" "$app/files/src/old/"
flatpak build "$app" sh -c '
  set -e; mkdir -p /app/bin
  cc -O1 -Wall -Werror -I/app/src/new /app/src/new/probe.c /app/src/new/luma-context.c -o /app/bin/probe $(pkg-config --cflags --libs gio-2.0)
  cc -O1 -DBASELINE -I/app/src/old /app/src/old/probe.c /app/src/old/luma-context.c -o /app/bin/probe-baseline $(pkg-config --cflags --libs gio-2.0)' 2>&1 | tee "$EVIDENCE/probe-build.log"
flatpak build-finish "$app" --command=probe >/dev/null
flatpak build-export "$work/repo" "$app" >/dev/null
flatpak --user remote-add --no-gpg-verify probe "$work/repo"
flatpak --user install -y --noninteractive probe org.projectluma.PresentationProbe >/dev/null
flatpak info --user --show-permissions org.projectluma.PresentationProbe > "$EVIDENCE/probe-permissions.txt"
log "probe permissions: $(tr '\n' ' ' < "$EVIDENCE/probe-permissions.txt")"

# -- The luma backend, bus-activated the way the package installs it --------
install -D -m 0644 "$SRC/src/luma-platform/portal/data/luma.portal" /usr/share/xdg-desktop-portal/portals/luma.portal
install -D -m 0644 "$SRC/src/luma-platform/portal/data/luma-appchooser.conf" /etc/xdg-desktop-portal/gnome-portals.conf
cat > "$work/luma-portal" <<W
#!/bin/sh
export PYTHONPATH=$SRC/src/luma-platform/portal:$SRC/src/luma-platform/appkit
exec python3 -c 'from luma_portal.service import main; raise SystemExit(main())' 2>>$EVIDENCE/luma-portal.log
W
chmod +x "$work/luma-portal"
sed "s|^Exec=.*|Exec=$work/luma-portal|; /^SystemdService/d" \
  "$SRC/src/luma-platform/portal/data/org.freedesktop.impl.portal.desktop.luma.service" \
  > /usr/share/dbus-1/services/org.freedesktop.impl.portal.desktop.luma.service

Xvfb :9 -nolisten tcp >/dev/null 2>&1 &
export DISPLAY=:9

dbus-run-session -- bash -s <<'S' 2>&1 | tee -a "$EVIDENCE/session.log"
set -euo pipefail
log() { printf '%s %s\n' "$(date -u +%T)" "$*"; }
here=$SRC/tests/integration/presentation-portal
python3 "$here/shell-state-stub.py" tablet & stub=$!
G_MESSAGES_DEBUG= /usr/libexec/xdg-desktop-portal -r >"$EVIDENCE/xdg-desktop-portal.log" 2>&1 & xdp=$!
for _ in $(seq 50); do gdbus introspect --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop >/dev/null 2>&1 && break; sleep 0.2; done
for _ in $(seq 50); do gdbus introspect --session --dest org.project_luma.ShellState1 --object-path /org/project_luma/ShellState1 >/dev/null 2>&1 && break; sleep 0.2; done
log "host ReadAll org.projectluma.presentation: $(gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop --method org.freedesktop.portal.Settings.ReadAll "['org.projectluma.presentation']")"
log "host ReadOne org.freedesktop.appearance color-scheme (GTK backend): $(gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop --method org.freedesktop.portal.Settings.ReadOne org.freedesktop.appearance color-scheme 2>&1)"
log "host ReadOne org.gnome.desktop.interface gtk-theme (GTK backend): $(gdbus call --session --dest org.freedesktop.portal.Desktop --object-path /org/freedesktop/portal/desktop --method org.freedesktop.portal.Settings.ReadOne org.gnome.desktop.interface gtk-theme 2>&1)"
gdbus monitor --session --dest org.freedesktop.portal.Desktop > "$EVIDENCE/portal-signals.log" 2>&1 & mon=$!

log "baseline (luma-context.c before ADR-058), sandboxed, shell in tablet:"
flatpak run --user --command=probe-baseline org.projectluma.PresentationProbe 1 > "$EVIDENCE/probe-baseline.jsonl" 2>&1 || true
cat "$EVIDENCE/probe-baseline.jsonl"

log "this tree, sandboxed, shell in tablet, then mobile, then desktop:"
flatpak run --user org.projectluma.PresentationProbe 9 > "$EVIDENCE/probe.jsonl" 2>"$EVIDENCE/probe.stderr" & probe=$!
sleep 5
gdbus call --session --dest org.project_luma.ShellState1 --object-path /org/project_luma/ShellState1 --method org.project_luma.ShellState1.Set mobile >/dev/null
sleep 2
gdbus call --session --dest org.project_luma.ShellState1 --object-path /org/project_luma/ShellState1 --method org.project_luma.ShellState1.Set desktop >/dev/null
wait $probe || true
cat "$EVIDENCE/probe.jsonl"
kill $mon $stub $xdp 2>/dev/null || true
S

# -- Verdict ------------------------------------------------------------------
python3 - "$EVIDENCE" <<'P' | tee "$EVIDENCE/verdict.txt"
import json, sys
from pathlib import Path
e = Path(sys.argv[1])
def lines(name):
    return [json.loads(l) for l in (e / name).read_text().splitlines() if l.startswith("{")]
new, old = lines("probe.jsonl"), lines("probe-baseline.jsonl")
perms = (e / "probe-permissions.txt").read_text()
by = lambda rows, phase: [r for r in rows if r["phase"] == phase]
checks = {
  "no talk-names": "talk" not in perms and "own" not in perms,
  "ShellState1 unreachable from the sandbox": not by(new, "shellstate-direct")[0]["reachable"],
  "portal merges luma + GTK namespaces": {"org.projectluma.presentation", "org.freedesktop.appearance"} <= set(by(new, "portal-namespaces")[0]["namespaces"]),
  "baseline stays desktop (the bug)": by(old, "initial")[0]["experience"] == "desktop",
  "tablet with the 44 px inset": (lambda r: r["experience"] == "tablet" and r["lumaui_tablet_mode"] and r["tablet_frame_top"] == 44 and not r["decorated"] and (r["status_height"], r["gesture_height"]) == (44, 28))(by(new, "initial")[0]),
  "live switch to mobile": any(r["experience"] == "mobile" for r in by(new, "changed")),
  "live switch to desktop, insets 0": (lambda r: r["experience"] == "desktop" and r["decorated"] and r["status_height"] == 0)(by(new, "final")[0]),
}
for name, ok in checks.items():
    print(("PASS " if ok else "FAIL ") + name)
sys.exit(0 if all(checks.values()) else 1)
P
