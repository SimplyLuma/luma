# luma-fold-gate

A foldable has a touchscreen on each side of the hinge and one of them always
faces away from the person. This service follows the hinge, inhibits that
touchscreen in the kernel (the input device's `inhibited` attribute) and
writes the posture, `folded` or `unfolded`, to `/run/luma/posture`:

- the Shell (`src/luma-shell-presentation/presentation.js`) lights the panel
  facing the person; the display profiles say which connector is `"panel":
  "inner"` and which `"outer"` (`config/mobile/display-geometry/`);
- the shell-state service picks Mobile folded and Tablet unfolded while the
  experience is Automatic.

The hinge is a lid switch (`SW_LID`, set while folded). udev starts the service
when a device's rules, numbered below 71, name one; other devices never run it:

| property | on the event node of |
|---|---|
| `LUMA_FOLD_HINGE=1` | the hinge switch |
| `LUMA_FOLD_PANEL=inner` / `outer` | each touchscreen |

    SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="gpio-keys", ENV{ID_INPUT_SWITCH}=="1", ENV{LUMA_FOLD_HINGE}="1"
    SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="Synaptics TouchComm Touchscreen", ENV{LUMA_FOLD_PANEL}="outer"
    SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="Goodix Berlin Capacitive TouchScreen", ENV{LUMA_FOLD_PANEL}="inner"

logind ignores the switch: folding never suspends. UPower must ignore it too
(`IgnoreLid=true` in the device's UPower.conf), or Mutter turns the outer panel
off like a closed laptop's.
