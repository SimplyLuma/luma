# TV login screen

`probe.js` starts a headless greeter (`gnome-shell --mode=gdm`) and records
whether TV posture reached it (the TV keyboard and
`org.projectluma.Shell.Remote`) and what the sign-in field's TV keyboard
action key says. `run.sh` runs it in a Luma OS tree container with this
directory at `/oracle/t`; `GREETER_CLASS` is written to
`/etc/luma-device-class`, `ORACLE_OVERLAY` loads `ui/main.js` and
`ui/lumaPresentation/` over the Shell's.

    podman run --rm -v $PWD:/oracle/t:Z -e GREETER_CLASS=tv \
      -e ORACLE_OVERLAY=/oracle/t/overlay <luma-os-tree-image> bash /oracle/t/run.sh

27 Nov 2026, gnome-shell 1.luma.215 + mutter 1.luma.34, llvmpipe, 1920x1080:

| main.js / tv.js | device class | TV posture | Remote service | action key | keyboard |
|---|---|---|---|---|---|
| 0411 | tv | on | owned | Sign In | shown |
| 0411 | desktop | off | none | (none) | none |
| stock | tv | off | none | (none) | none |

Before the input source is known (no localed answer yet) the TV keyboard
waits for `current-source-changed`; building it earlier threw in
`Keyboard.getCurrentGroup`.
