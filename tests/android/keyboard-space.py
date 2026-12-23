#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Fields must keep the app visible: LumaInputMethod may cover only what the host keyboard covers.

Builds the input method from patches/android-hardware-waydroid/0022 and a test app, installs both
on an Android emulator and repeats clicks, Tab, typing, resizes and Escape without a host keyboard,
then with one. Refuses real devices: it injects input.
"""
import argparse, os, pathlib, re, shutil, subprocess, sys, tempfile, time

HERE = pathlib.Path(__file__).resolve().parent
PATCH = HERE.parents[1] / "patches/android-hardware-waydroid/0022-luma-host-text-input.patch"
IME, APP = "org.projectluma.inputmethod", "org.projectluma.keyboardspacetest"
SERVICE = "LumaInputMethod/src/org/projectluma/inputmethod/LumaInputMethodService.java"
# Stands in for the composer's Inset record; everything after onHostInset is production code.
HOOK = """        super.onCreate();
        registerReceiver(new android.content.BroadcastReceiver() {
            @Override public void onReceive(android.content.Context c, android.content.Intent i) {
                onHostInset(i.getIntExtra("height", 0));
            }
        }, new android.content.IntentFilter("test.HOST_INSET"), android.content.Context.RECEIVER_EXPORTED);
"""


def build(sdk, work, name, manifest, sources, res=None):
    tools = sorted((sdk / "build-tools").iterdir())[-1]
    jar = sorted((sdk / "platforms").iterdir())[-1] / "android.jar"
    java = pathlib.Path(os.environ["JAVA_HOME"]) / "bin"
    out = work / name
    (out / "classes").mkdir(parents=True)
    run = lambda *a: subprocess.run([str(x) for x in a], check=True, cwd=out,
                                    env={**os.environ, "PATH": f"{java}:{os.environ['PATH']}"})
    link = [tools / "aapt2", "link", "-I", jar, "--manifest", manifest, "-o", "app.apk",
            "--min-sdk-version", "33", "--target-sdk-version", "33"]
    if res:
        run(tools / "aapt2", "compile", "--dir", res, "-o", "res.zip")
        link.append("res.zip")
    run(*link)
    run(java / "javac", "-nowarn", "--release", "11", "-cp", jar, "-d", "classes", *sources)
    run(tools / "d8", "--min-api", "33", "--lib", jar, "--output", ".", *(out / "classes").rglob("*.class"))
    run("zip", "-qj", "app.apk", "classes.dex")
    run(tools / "zipalign", "-f", "4", "app.apk", "aligned.apk")
    key = work / "test.jks"
    if not key.exists():
        run(java / "keytool", "-genkeypair", "-keystore", key, "-storepass", "synthetic", "-alias", "t",
            "-keyalg", "RSA", "-dname", "CN=test", "-validity", "2")
    run(tools / "apksigner", "sign", "--ks", key, "--ks-pass", "pass:synthetic", "aligned.apk")
    return out / "aligned.apk"


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--sdk", type=pathlib.Path, required=True)
    args.add_argument("--serial", required=True)
    args.add_argument("--patch", type=pathlib.Path, default=PATCH)
    args.add_argument("--repeat", type=int, default=20)
    args = args.parse_args()
    if not re.fullmatch(r"emulator-\d+", args.serial):
        sys.exit("only an emulator: this test injects taps and keys")
    adb = lambda *a: subprocess.run([args.sdk / "platform-tools/adb", "-s", args.serial, *map(str, a)],
                                    check=True, text=True, capture_output=True).stdout
    work = pathlib.Path(tempfile.mkdtemp(prefix="keyboard-space-"))
    failures, checks = [], 0
    try:
        subprocess.run(["git", "init", "-q"], check=True, cwd=work)
        subprocess.run(["git", "apply", "--include=LumaInputMethod/*", args.patch.resolve()], check=True, cwd=work)
        service = work / SERVICE
        text = service.read_text()
        assert text.count("        super.onCreate();\n") == 1
        service.write_text(text.replace("        super.onCreate();\n", HOOK))
        manifest = work / "LumaInputMethod/AndroidManifest.xml"
        # The emulator's platform key is not ours: run without the system UID.
        manifest.write_text(re.sub(r'\s+android:sharedUserId="[^"]*"', "", manifest.read_text()))
        ime = build(args.sdk, work, "ime", manifest, (work / "LumaInputMethod/src").rglob("*.java"),
                    work / "LumaInputMethod/res")
        app = build(args.sdk, work, "app", HERE / "keyboard-space/AndroidManifest.xml",
                    [HERE / "keyboard-space/Main.java"])
        for name, apk in ((IME, ime), (APP, app)):  # each run signs with a new key
            adb("shell", f"pm uninstall {name} >/dev/null 2>&1 || true")
            adb("install", apk)
        adb("shell", "ime", "enable", f"{IME}/.LumaInputMethodService")
        adb("shell", "ime", "set", f"{IME}/.LumaInputMethodService")
        adb("shell", "am", "force-stop", APP)
        adb("logcat", "-c")
        adb("shell", "am", "start", "-W", "-n", f"{APP}/.Main")
        time.sleep(6)

        def state():
            lines = adb("logcat", "-d", "-v", "raw", "-s", "KeyboardSpace:I").splitlines()
            return dict(f.split("=") for f in [l for l in lines if l.startswith("window=")][-1].split())

        def check(step, shown, covered=0):
            nonlocal checks
            time.sleep(1.2)
            s, checks = state(), checks + 1
            bars = 300  # status and navigation bars, native field excluded
            ok = (int(s["page"]) >= (50 if not covered else 25)
                  and int(s["web"]) >= int(s["window"]) - covered - 150 - bars
                  and (not shown or s["shown"] == "true") and abs(int(s["ime"]) - (covered if shown else 0)) <= 150)
            if not ok:
                failures.append(f"{step}: {s}")

        def tap(css_y):
            s = state()
            y = int(s["top"]) - 75 if css_y is None else int(s["top"]) + css_y * int(s["scale"]) // 100
            adb("shell", "input", "tap", 150, y)

        def cycle(label, covered=0):
            tap(20); check(f"{label} click email", True, covered)
            adb("shell", "input", "text", "dummy"); adb("shell", "input", "keyevent", "KEYCODE_TAB")
            check(f"{label} tab to password", True, covered)
            adb("shell", "input", "text", "dummy"); check(f"{label} type password", True, covered)
            tap(None); check(f"{label} click native field", True, covered)
            tap(80); check(f"{label} click password", True, covered)

        size = adb("shell", "wm", "size").split()[-1]
        width, height = map(int, size.split("x"))
        check("start", False)
        for i in range(args.repeat):
            cycle(f"{i}")
            adb("shell", "wm", "size", f"{width}x{height - 200}" if i % 2 == 0 else size)
            check(f"{i} resize", False)
            adb("shell", "input", "keyevent", "KEYCODE_ESCAPE"); check(f"{i} escape", False)
        adb("shell", "wm", "size", "reset")
        for covered in (700, 0):  # the host keyboard appears, then goes away
            adb("shell", "am", "broadcast", "-a", "test.HOST_INSET", "-p", IME, "--ei", "height", covered)
            cycle(f"host keyboard {covered}", covered)
        crashes = adb("logcat", "-d", "-s", "AndroidRuntime:E").count(IME)
        tiles = adb("logcat", "-d", "-s", "chromium:E").count("tile memory limits exceeded")
    finally:
        subprocess.run([args.sdk / "platform-tools/adb", "-s", args.serial, "shell", "wm", "size", "reset"])
        shutil.rmtree(work)
    print(f"{checks - len(failures)}/{checks} checks passed, {crashes} input method crashes, {tiles} tile memory errors")
    print("\n".join(failures[:12]))
    sys.exit(bool(failures or crashes))


main()
