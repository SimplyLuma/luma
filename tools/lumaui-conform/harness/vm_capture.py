#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""lumaui-conform, VM route: app PNGs for a pixel-mode scenario from a Luma test VM at scale 2.

    vm_capture.py <stage-dir> <variant>... [--keep]

Runs on the VM host (vm-capture.sh stages and starts it). <stage-dir> must sit inside the rig
directory, which the guest mounts read-only at /mnt/step3, and holds:
  scenario.json                    the scenario; its "vm" section (below) drives the capture
  fixtures/                        the "vm.fixtures" files and directories, by basename
  spec/<variant>/spec-<state>.png  the reference at spec.scale, with spec-<state>.json (the boxes)
Writes shots/<variant>/<state>.png (the whole screen) and pngs/<variant>/<state>.png (the shot
cropped to the reference: the offset with the smallest mean colour difference over the bounding
box of the "vm.align" group's boxes; same size as the reference, no resampling).

The rig is vmctl.py in $LUMAUI_CONFORM_VM_RIG (up --gl, wait, ssh, user, down). The VM is taken
through the rig's holder file, booted at $LUMAUI_CONFORM_VM_RES physical pixels (default
2560x3600, scale 2 = 1280x1800 logical), the packages in $LUMAUI_CONFORM_VM_RPMS (a directory
of RPMs) are put over /usr (rpm-ostree usroverlay, gone at the next boot), a capture extension
puts the Shell in unsafe mode, and GDM is restarted. Every exit shuts the VM down and releases
the holder, unless --keep (then the next run reuses the running VM).

Scenario, "vm" section:
  "launch": "gnome-control-center"        the command, started in the session with the env below
  "kill": "pkill -x gnome-control-c"      stops it between states
  "window": "org.luma.Settings.Fixture"   app id or WM class of its window (as launched with the env)
  "size": [1062, 1720]                    window frame size in logical px (omit: the app's own)
  "phone_size": [400, 1720]               the same for --phone variants
  "wait": 12                              seconds from launch to shot
  "align": "content"                      spec group whose bounding box aligns the crop
  "fixtures": ["tests/fixtures/x.json"]   staged to fixtures/<basename>; {fixtures} in env is that dir
  "env": {"K": "V"}                       for every state
  "states": {"<state>": {"env": {...}, "derive": {"from": "x.json", "to": "y.json", "set": {"a/b/c": true}}}}
"derive" writes fixtures/<to>: fixtures/<from> with each slash path set to its value (vm-capture.sh
does it while staging).
"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import subprocess
import sys
import time

RIG = os.environ.get("LUMAUI_CONFORM_VM_RIG", "/srv/ssd-build/app-model-appdir")
HOLDER = os.environ.get("LUMAUI_CONFORM_VM_HOLDER", "/srv/ssd-build/app-model-VM-HOLDER")
RPMS = os.environ.get("LUMAUI_CONFORM_VM_RPMS", "")
RES = os.environ.get("LUMAUI_CONFORM_VM_RES", "2560x3600")
GUEST_RIG = "/mnt/step3"
USER = "luma-review"
EXT = "lumaui-conform@projectluma.org"
EXT_JS = """import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
export default class Conform extends Extension {
    enable() { global.context.unsafe_mode = true; }
    disable() {}
}
"""


def log(*a):
    print("vm:", *a, flush=True)


def vmctl(*args, timeout=900, check=True):
    env = dict(os.environ, T=str(timeout))
    xres, yres = RES.split("x")
    env.update(XRES=xres, YRES=yres)
    r = subprocess.run(["python3", os.path.join(RIG, "vmctl.py"), *args], cwd=RIG, env=env,
                       capture_output=True, text=True, timeout=timeout + 60)
    if check and r.returncode != 0:
        raise SystemExit(f"vm: vmctl {args[0]} failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-600:]}")
    return r


def root(cmd, timeout=900, check=True):
    return vmctl("ssh", cmd, timeout=timeout, check=check)


def user(cmd, timeout=300, check=True):
    return vmctl("user", cmd, timeout=timeout, check=check)


def shell_eval(js):
    r = user("gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell "
             f"--method org.gnome.Shell.Eval {shlex.quote(js)}", timeout=60, check=False)
    return r.stdout.strip()


def running():
    pid = os.path.join(RIG, "vm", "pid")
    if not os.path.exists(pid):
        return False
    return subprocess.run(["kill", "-0", open(pid).read().strip()], capture_output=True).returncode == 0


def session_up():
    return root(f"loginctl list-sessions --no-legend | grep -q '{USER} seat0'", timeout=30, check=False).returncode == 0


def restart_session():
    # GDM can miss its autologin on a cold Shell; try it up to three times.
    for attempt in range(3):
        root("systemctl restart gdm", timeout=60, check=False)
        for _ in range(48):
            time.sleep(5)
            if session_up():
                time.sleep(20)
                return
        log(f"no session after GDM restart {attempt + 1}")
    raise SystemExit("vm: the desktop session did not come back")


def prepare(stage_guest):
    log("preparing the guest")
    steps = [
        f"mountpoint -q {GUEST_RIG} || {{ mkdir -p {GUEST_RIG}; mount -t 9p -o trans=virtio,ro,version=9p2000.L,msize=1048576 appdir {GUEST_RIG}; }}",
        "touch /usr/.w 2>/dev/null && rm -f /usr/.w || rpm-ostree usroverlay >/dev/null",
    ]
    if RPMS:
        steps.append(f"LUMA_RPM_PASSTHROUGH=1 rpm -Uvh --nodeps --force {stage_guest}/rpms/*.rpm 2>&1 | tail -1")
    ext = f"/home/{USER}/.local/share/gnome-shell/extensions/{EXT}"
    meta = json.dumps({"uuid": EXT, "name": "lumaui-conform", "description": "capture driver", "shell-version": ["50"]})
    steps += [
        f"mkdir -p {ext} && printf %s {shlex.quote(meta)} > {ext}/metadata.json && printf %s {shlex.quote(EXT_JS)} > {ext}/extension.js",
        f"chown -R {USER}: /home/{USER}/.local/share/gnome-shell",
        f"rm -rf /var/tmp/lcfx && cp -r {stage_guest}/fixtures /var/tmp/lcfx && chmod -R a+rX /var/tmp/lcfx",
    ]
    r = root(" && ".join(steps), timeout=900)
    log("guest:", r.stdout.strip().replace("\n", " | ")[-300:])
    user("gsettings set org.gnome.shell disable-user-extensions false; "
         f"gsettings set org.gnome.shell enabled-extensions \"['{EXT}']\"; "
         "systemctl --user set-environment LUMA_MUTTER_ALLOW_SOFTWARE_BLUR=1", timeout=60)
    restart_session()
    user("gsettings set org.gnome.desktop.session idle-delay 0; gsettings set org.gnome.desktop.screensaver lock-enabled false; "
         "gsettings set org.gnome.desktop.notifications show-banners false", timeout=60, check=False)
    if "'true'" not in shell_eval("global.context.unsafe_mode"):
        raise SystemExit("vm: the Shell is not in unsafe mode (the capture extension did not load)")
    set_scale()


def set_scale():
    """Scale 2 on the one monitor, through DisplayConfig. Temporary (method 1): a persistent change
    opens the Shell's "Keep these display settings?" prompt, which reverts it after 20 s. It lasts
    until the session restarts, so every run applies it again."""
    xres, yres = RES.split("x")
    state = user("gdbus call --session --dest org.gnome.Mutter.DisplayConfig --object-path /org/gnome/Mutter/DisplayConfig "
                 "--method org.gnome.Mutter.DisplayConfig.GetCurrentState", timeout=60).stdout
    serial = re.match(r"\(uint32 (\d+)", state).group(1)
    connector = re.search(r"\(\('([^']+)', '[^']*', '[^']*', '[^']*'\)", state).group(1)
    mode = next(m for m in re.findall(r"\('(" + xres + "x" + yres + r"@[0-9.]+)'", state))
    cfg = f"[(0, 0, 2.0, uint32 0, true, [('{connector}', '{mode}', @a{{sv}} {{}})])]"
    r = user("gdbus call --session --dest org.gnome.Mutter.DisplayConfig --object-path /org/gnome/Mutter/DisplayConfig "
             f"--method org.gnome.Mutter.DisplayConfig.ApplyMonitorsConfig {serial} 1 {shlex.quote(cfg)} '@a{{sv}} {{}}'",
             timeout=60, check=False)
    time.sleep(4)
    got = shell_eval("(() => { const [w, h] = global.display.get_size(); return `${w}x${h}@${global.display.get_monitor_scale(0)}`; })()")
    log(f"display {connector} {mode} -> {got} {r.stderr.strip()[:200]}")
    if not re.search(r"x\d+@2(\.0)?\b", got):  # Eval returns a JSON string: (true, '"1280x1800@2"')
        raise SystemExit(f"vm: scale 2 did not apply: {got}")


def move_pointer(x, y):
    sys.path.insert(0, "/srv/luma-build/depot-review/source/tools/depot-review")
    from depot_review import vm
    xres, yres = (int(v) for v in RES.split("x"))
    q = vm.QMP(os.path.join(RIG, "vm", "qmp.sock"))
    q.command("input-send-event", events=[{"type": "abs", "data": {"axis": "x", "value": x * 32767 // xres}},
                                          {"type": "abs", "data": {"axis": "y", "value": y * 32767 // yres}}])


def shoot(png):
    """The whole screen at full size through the Shell (allowed in unsafe mode). QEMU's VNC server
    caps the framebuffer at 2160 rows, so a vncdo shot of a 3600-row screen is cut off."""
    g = "/tmp/lc-shot.png"
    r = user(f"rm -f {g}; gdbus call --session --dest org.gnome.Shell.Screenshot --object-path /org/gnome/Shell/Screenshot "
             f"--method org.gnome.Shell.Screenshot.Screenshot false false {g} >/dev/null && base64 -w0 {g}", timeout=120)
    with open(png, "wb") as f:
        f.write(base64.b64decode(r.stdout.strip()))


def place(window, size, move=True):
    w, h = size if size else (0, 0)
    mv = ("try { w.unmaximize(); } catch (e) { try { w.unmaximize(3); } catch (e2) {} } "
          f"const r0 = w.get_frame_rect(); w.move_resize_frame(false, 40, 48, {w} || r0.width, {h} || r0.height); "
          "w.activate(global.get_current_time()); "
          # Nothing else on screen: a narrow (phone) window leaves room for other windows beside it.
          "global.display.list_all_windows().filter(m => m !== w && m.can_minimize()).forEach(m => m.minimize()); ") if move else ""
    js = ("(() => { const w = global.display.list_all_windows().find(m => [m.get_gtk_application_id(), m.get_wm_class()]"
          f".some(v => (v || '').includes({json.dumps(window)}))); if (!w) return 'none'; "
          f"{mv}const r = w.get_frame_rect(); return [r.x, r.y, r.width, r.height].join(','); }})()")
    return shell_eval(js)


def variant_theme(variant):
    dark = variant.startswith("dark")
    user(f"gsettings set org.gnome.desktop.interface color-scheme {'prefer-dark' if dark else 'default'}; "
         f"gsettings set org.project_luma.shell-state surface-treatment {'dark' if dark else 'light'} 2>/dev/null; sleep 2",
         timeout=60, check=False)


def capture(stage, variant, scenario):
    vmc = scenario["vm"]
    phone = variant.endswith("-phone")
    states = scenario.get("phone_states") if phone and scenario.get("phone_states") else [s["name"] for s in scenario["states"]]
    size = vmc.get("phone_size") if phone else vmc.get("size")
    variant_theme(variant)
    got = shell_eval("global.display.get_monitor_scale(0)")
    if not re.search(r"'2(\.0)?'", got):
        raise SystemExit(f"vm: the monitor scale is {got}, not 2")
    os.makedirs(os.path.join(stage, "shots", variant), exist_ok=True)
    xres, yres = (int(v) for v in RES.split("x"))
    for st in states:
        env = {**vmc.get("env", {}), **vmc.get("states", {}).get(st, {}).get("env", {})}
        env = " ".join(f"{k}={shlex.quote(v.replace('{fixtures}', '/var/tmp/lcfx'))}" for k, v in env.items())
        user(f"{vmc['kill']} >/dev/null 2>&1; sleep 1; env {env} setsid {vmc['launch']} >/tmp/lc-{variant}-{st}.log 2>&1 < /dev/null & "
             f"sleep {vmc.get('wait', 12)}", timeout=120, check=False)
        rect = place(vmc["window"], size)
        time.sleep(3)
        if "none" not in rect:  # the move/resize is asynchronous: report where the window ended up
            rect = place(vmc["window"], None, move=False)
        move_pointer(xres - 4, yres - 4)
        time.sleep(1)
        png = os.path.join(stage, "shots", variant, f"{st}.png")
        shoot(png)
        tail = user(f"tail -2 /tmp/lc-{variant}-{st}.log", timeout=30, check=False).stdout.strip().replace("\n", " | ")
        log(f"{variant} {st}: window {rect} -> {png} {tail[-160:]}")
    user(f"{vmc['kill']} >/dev/null 2>&1; true", timeout=30, check=False)


def crop(stage, variant, scenario):
    import numpy as np
    from PIL import Image
    group = scenario["vm"].get("align", "content")
    k = float(scenario.get("spec", {}).get("scale", 1))
    out = os.path.join(stage, "pngs", variant)
    os.makedirs(out, exist_ok=True)
    shots = os.path.join(stage, "shots", variant)
    for name in sorted(os.listdir(shots)):
        st = name[:-4]
        spec_png = os.path.join(stage, "spec", variant, f"spec-{st}.png")
        if not os.path.exists(spec_png):
            log(f"{variant} {st}: no reference {spec_png}"); continue
        spec = np.asarray(Image.open(spec_png).convert("RGB"), dtype=np.float32)
        img = Image.open(os.path.join(shots, name)).convert("RGB")
        shot = np.asarray(img, dtype=np.float32)
        H, W = spec.shape[:2]
        if shot.shape[0] < H or shot.shape[1] < W:
            raise SystemExit(f"vm: {variant} {st}: the shot {shot.shape[1]}x{shot.shape[0]} is smaller than the reference {W}x{H}")
        boxes = [b for g in json.load(open(os.path.join(stage, "spec", variant, f"spec-{st}.json"))).get("groups", [])
                 if g["name"] == group for b in g["boxes"]]
        if boxes:
            mx0 = max(0, int(k * min(b["x"] for b in boxes))); my0 = max(0, int(k * min(b["y"] for b in boxes)))
            mx1 = min(W, int(k * max(b["x"] + b["w"] for b in boxes))); my1 = min(H, int(k * max(b["y"] + b["h"] for b in boxes)))
        else:
            mx0, my0, mx1, my1 = 0, 0, W, H
        # Coarse to fine: every offset at 1/8, then +-10 steps at 1/2, then +-3 px at full size. The
        # coarse levels average f x f blocks (striding aliases on text and can settle a column off),
        # and the score is the normalised cross-correlation of edge maps (gradient magnitude), not a
        # colour difference: on a light page a blank stretch of window is as close in colour as the
        # real position, and a difference of edges favours blank wallpaper when the layouts differ.
        def reduce(arr, f):
            if f > 1:
                h, w = arr.shape[0] // f * f, arr.shape[1] // f * f
                arr = arr[:h, :w].reshape(h // f, f, w // f, f, 3).mean(axis=(1, 3))
            g = arr.mean(axis=2)
            e = np.zeros_like(g)
            e[:, :-1] += np.abs(np.diff(g, axis=1)); e[:-1, :] += np.abs(np.diff(g, axis=0))
            return e
        best = None
        for f, r in ((8, None), (2, 10), (1, 3)):
            a = reduce(shot, f)
            s = reduce(spec, f)[my0 // f:my1 // f, mx0 // f:mx1 // f]
            sh, sw = s.shape[:2]
            if best is None:
                cands = [(x, y) for y in range(0, (shot.shape[0] - H) // f + 1) for x in range(0, (shot.shape[1] - W) // f + 1)]
            else:
                bx, by = best[1] // f, best[2] // f
                cands = [(bx + dx, by + dy) for dy in range(-r, r + 1) for dx in range(-r, r + 1)]
            cur = None
            for x, y in cands:
                X, Y = x * f, y * f
                if X < 0 or Y < 0 or X + W > shot.shape[1] or Y + H > shot.shape[0]:
                    continue
                ax, ay = X // f + mx0 // f, Y // f + my0 // f
                win = a[ay:ay + sh, ax:ax + sw]
                if win.shape != s.shape:
                    continue
                d = -float((win * s).sum() / (np.sqrt((win * win).sum() * (s * s).sum()) + 1e-9))
                if cur is None or d < cur[0]:
                    cur = (d, X, Y)
            best = cur
        e, X, Y = best
        d = float(np.abs(shot[Y + my0:Y + my1, X + mx0:X + mx1] - spec[my0:my1, mx0:mx1]).mean())
        img.crop((X, Y, X + W, Y + H)).save(os.path.join(out, f"{st}.png"))
        log(f"{variant} {st}: crop at {X},{Y} {W}x{H}, over '{group}': edge correlation {-e:.3f}, mean abs diff {d:.1f}")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    keep = "--keep" in sys.argv
    stage, variants = os.path.abspath(args[0]), args[1:]
    if not stage.startswith(RIG + "/"):
        raise SystemExit(f"vm: the stage must be inside {RIG} (the guest's {GUEST_RIG})")
    stage_guest = GUEST_RIG + stage[len(RIG):]
    scenario = json.load(open(os.path.join(stage, "scenario.json")))
    mine = f"lumaui-conform vm-capture pid {os.getpid()} {time.strftime('%F %T')}\n"
    if os.path.exists(HOLDER) and not open(HOLDER).read().startswith("lumaui-conform vm-capture"):
        raise SystemExit(f"vm: the VM is held: {open(HOLDER).read().strip()}")
    with open(HOLDER, "w") as f:
        f.write(mine)
    try:
        if not running():
            log(f"booting at {RES}")
            vmctl("up", "--gl")
            log(vmctl("wait", timeout=900).stdout.strip())
            prepare(stage_guest)
        else:
            if not session_up():
                restart_session()
            root(f"rm -rf /var/tmp/lcfx && cp -r {stage_guest}/fixtures /var/tmp/lcfx && chmod -R a+rX /var/tmp/lcfx")
            set_scale()
        for v in variants:
            capture(stage, v, scenario)
            crop(stage, v, scenario)
    finally:
        if not keep:
            log("shutting the VM down")
            vmctl("down", timeout=60, check=False)
            if os.path.exists(HOLDER) and open(HOLDER).read() == mine:
                os.remove(HOLDER)
        else:
            log("VM kept running; the holder stays taken")
    return 0


if __name__ == "__main__":
    sys.exit(main())
