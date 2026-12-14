# Double tap to wake

Findings behind Mutter 0060 and what still blocks waking from suspend. Measured
on a Surface Pro 12-inch (`microsoft,surface-pro-12in`, X1P42100, kernel
7.3.0-1.luma.surface12, Mutter 50.4 luma.36) on 2026-12-10, read-only.

## Hardware

| | Touch | Pen |
|---|---|---|
| Controller | ELAN 04F3:45FC, one HID device | same device, Pen collection |
| Bus | I2C-HID, `geni` I2C a80000 bus 0, address 0x16, `i2c_hid_of` | same |
| Kernel | `hid-multitouch`, input "hid-over-i2c 04F3:45FC" | "hid-over-i2c 04F3:45FC Stylus" |
| Interrupt | TLMM GPIO 38, level low | same |
| DT wake | `wakeup-source`; `power/wakeup` enabled; GPIO 38 is PDC pin 113 in `pinctrl-x1e80100` | same |

The HID descriptor has the standard Touch Screen (0x0D:0x04) and Pen
(0x0D:0x02) collections plus vendor collections (0xFF00, 0xFF0B, 0xFF0D,
0xFF0F, 0xFFF4, 0x01FF). No standard usage covers a wake gesture, and the
vendor feature reports are undocumented. libwacom has no entry for 45FC;
Mutter maps both the touchscreen and the pen to the built-in panel
(`org.gnome.Mutter.InputMapping.GetDeviceMapping` gives 0,0 1464x976 for
both).

## Screen off, system running (the common case)

gsd-power turns the panel off through DisplayConfig `PowerSaveMode` after
`idle-delay` (120 s on the Surface). Any input that resets Mutter's idle time
(`handle_idletime_for_event()` in `events.c`) wakes it: gsd-power's user-active
watch sets the display back to normal.

Before 0060:

- **Finger:** Mutter's input mapper (`input_mapper_power_save_mode_changed_cb`)
  disables the built-in touchscreen in libinput while the panel is off, but
  only in touch mode (no keyboard). Seen on the Surface while blanked:
  gnome-shell held `/dev/input/event5` (pen) open and not `event1`
  (touchscreen). So with the cover detached a finger does nothing; with the
  keyboard attached the touchscreen stays enabled and any single touch wakes.
- **Pen:** the mapper never disables tablets, so pen events (proximity, hover,
  tip) reach the idle monitor and any pen activity near the glass wakes the
  panel.
- **Power button:** `power-button-action` is `interactive` on the Surface;
  gsd-media-keys shows the power-off dialog when unlocked and does nothing on
  the lock screen. The panel goes dark by idle only.

With 0060 (`org.projectluma.peripherals.touchscreen double-tap-to-wake`, on by
default) the touchscreen stays enabled while the panel is off; touch and pen
contacts on a screen-mapped digitizer are taken before clients and the idle
monitor; a double tap (two single-contact taps under 250 ms each, second down
40-300 ms after the first lifts, within 12 mm, no drag, second contact or palm
cancel) resets the idle time, which wakes the panel exactly as a key press
does. Shared code: it works on any Mutter-based Luma device with a
touchscreen or display pen. Phosh-based phones are not covered.

`tests/mutter/screen-wake/run.sh` checks this headless with a virtual
touchscreen. Against mutter 50.4-1.luma.39 (CI build) and gnome-shell
50.6-1.fc44 in a Fedora 44 container: 12 of 12 cases pass (single tap,
double tap, far apart, slow, long press, drag, two fingers, a contact held
across the blank, setting off).

## Suspended (s2idle)

The Surface defaults to `mem_sleep` s2idle, but nothing suspends it on its own
(`sleep-inactive-ac-type` and `-battery-type` are `nothing`). This boot: two
suspends, last wake IRQ 199 = `pmic_pwrkey`; the touch controller's wakeup
source has `wakeup_count` 0.

What blocks touch wake from s2idle:

1. **The controller sleeps.** On system suspend `i2c_hid_core_suspend()` sends
   HID `SET_POWER(SLEEP)` (04F3:45FC has no `I2C_HID_QUIRK_NO_SLEEP_ON_SUSPEND`)
   and disables the IRQ. The I2C core arms GPIO 38 as the wake IRQ
   (`wakeup-source`) and the PDC can route it, but a digitizer in HID SLEEP is
   not expected to scan.
2. **No filter before resume.** If the controller were kept scanning, every
   contact (a bag, a palm) would resume the whole system: the wake IRQ resumes
   on the first interrupt. Phones avoid this with a firmware gesture mode
   that interrupts only on a double tap; this controller exposes no documented
   gesture mode (see the descriptor above). Filtering in the kernel would mean
   reading I2C reports in the noirq phase while the GENI controller is
   suspended.
3. **Power.** A scanning digitizer during suspend costs standby battery, which
   the double tap does not repay on a device that does not auto-suspend.

So suspend wake stays on the power button and the keyboard. One experiment
would settle point 1 for this unit: suspend, tap the screen several times,
then read `/sys/power/pm_wakeup_irq` and
`/sys/class/wakeup/*/wakeup_count` for `0-0016` after waking with the power
button.

## Prior art (background, not measured here)

- Android DT2W: the touch controller runs a low-power gesture mode in suspend
  and raises an interrupt (reported as a wake key) only for the gesture.
- Windows Modern Standby on Surface turns the digitizer off with the display;
  it does not offer tap to wake.
- Phosh and Plasma Mobile have no double tap to wake on Linux phones.
