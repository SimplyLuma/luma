# Pixel 9 (tokay)

Luma on the Pixel 9 reuses the Pixel 9 Pro Fold (comet) stack in `scripts/mobile/pixel9-fold`
and `patches/linux-zumapro/comet-daily8`. linux-zumapro is tokay-based, so the Fold kernel
builds for tokay with `PROBE_DTB=zumapro-tokay`.

## Kernel

`luma/tokay-daily1` = `luma/comet-daily8-try` (961df0dcb) + `patches/linux-zumapro/tokay-daily1`:

- 0001: tokay USF sensor registry names (upstream listed komodo files).
- 0002: drop the bring-up block that kept PCIe0, cp-power, the CP SPMI bus and the modem disabled.
- 0003: panel: no reset in prepare, display-off only in disable (the panel never came back after screen-off).
- 0004: reserve the firmware-owned RAM the stock tokay DT reserves (seclog, debug-snapshot logs, ABL, GSA page, DSP/TPU, xHCI pool).
- 0005: arm64 luma boot: import the bootloader's runtime no-map carve-outs (`sec_dram`, `sec_pt`, `pkvm_guest_firmware`). Without it Linux used TrustZone memory as RAM: under memory pressure, corrupted reads and hard lockups (a 2.9 GB ostree apply died every time; passes at full speed with it). Shared code: the Fold needs it too.
- 0006-0009: panel experiments and their reverts (net: the 0003 driver).
- 0010: `google,dsc-comp-align = <4>` on `&dsim0`. The DSIM default of 8 expected 2 x 184 compressed pixels a line where the DECON sends 2 x 180: no frame ever completed and the panel kept the boot logo. This is what makes the screen work.
- 0011: AoC speaker playback position runs on the clock, capped at the AoC read counter and at most a ring behind it. The AoC reads up to a ring at once on a start, so after an underrun at a small quantum hw_ptr hit appl_ptr at every restart and the stream never recovered (`snd_pcm_avail after recover: Broken pipe`). Branch `luma/tokay-aoc-xrun`.

## Initramfs

Fold `fold-luma-initramfs-daily-v7` inputs with:

- tokay firmware in `/luma-fold/firmware` (not in Git): `brcm/brcmfmac4390b1-pcie.{bin,txt,clm_blob,txcap_blob}`,
  `google/zumapro/aoc.bin` and `cirrus/cs35l41-dsp1-spk-prot-tokay{.wmfw,.bin,-r.bin}` from the
  phone's vendor partition; `brcm/BCM.hcd` (`/vendor/firmware/brcm/BCM_200.hcd`) and
  `google/usf/tokay/**.reg` (`/vendor/etc/sensors/registry`) from the tokay vendor image.
- hooks 89/95/99 (fold touch, hinge gate, output cycle) and 86/87-survey removed.
- `initramfs-hooks/77-luma-tokay.sh`: masks luma-fold-gate / luma-fold-outputs (one panel, no
  hinge) and installs `luma-tokay-apn.py` (data-mode APN from the SIM's MCC/MNC via
  mobile-broadband-provider-info instead of the Fold's tello).
- deviceinfo name "Pixel 9" (USB NCM gadget).

`modem/luma-fold-modem.sh` derives the board id from the bootloader's `/chosen/plat` words on
non-Fold boards (tokay: platform 6, product 10, stage 6, rf_sub 1 → RF table rfid 425).

## Shared Luma shell (GNOME Shell)

`initramfs-hooks/89-luma-tokay-session.sh` (initramfs v2): GDM autologin, `/etc/luma-device-class` = mobile,
`LUMA_DEVICE_CLASS=handheld` in `/etc/environment.d`, mmsd-tng in the session, and the shared
`config/mobile/luma-shell-handheld.dconf` as `/etc/dconf/db/luma.d/10-luma-handheld` (copied into the
initramfs inputs as `luma-fold/luma-shell-handheld.dconf`): without it gsd-media-keys keeps the Power key
and its default action is suspend (masked), so Power never blanked the screen.

Kernel command line adds `exynosdrm.pkt_go=1`: DCS commands use the PKT_GO release, so display-off and
backlight writes reach the panel at screen-off (they timed out waiting for a command window that never
opens once frames stop). The Mobile Data toggle is GNOME Shell patch 0303 on main.

## Android

`build-tokay-v22.sh` adds `ANDROID_BINDER_IPC`, `ANDROID_BINDERFS`, `DMABUF_HEAPS`/`DMABUF_HEAPS_SYSTEM`
(Codec2 allocates from /dev/dma_heap; without it media playback fails with NO_MEMORY) and the container netfilter set in
`kernel/android-netfilter.list` (nf_tables, iptables-nft compat, NAT/masquerade v4/v6, bridge netfilter,
UNIX/PACKET/NETLINK_DIAG) with `DYNAMIC_DEBUG` off; the image guard still covers its place.
Images: the Mesa 26.3 pair (luma-android-images 1.luma.11 payload) at `/usr/share/waydroid-extra/images`
with `luma-images.json`; `luma-android-initialize` selects renderD129 (panthor) over renderD128
(exynos-drm). Waydroid and luma-android-runtime need their SELinux modules (`waydroid.pp`,
`luma_android_runtime.cil`) so `luma-waydroid-container` enters `waydroid_t`; commits composed without
scriptlets take labels from the booted policy (`--selinux-policy=/`), not the base.

## Build and install

- `build-tokay-v25.sh` (v23 + `aoc-gesture-wake` and `touch_bus_negotiator`: with the panel off the touch driver hands the bus to AoC and a single tap reports KEY_WAKEUP; luma-build, `OSTREE_PATH=/ostree/boot.N/luma/<bootcsum>/0`) →
  `candidates/luma-tokay-v25/boot.img`; `probe/build-tokay.sh` is `build-comet-probe.sh` with the model
  check set to "Pixel 9". Every `ostree admin deploy` flips boot.0/boot.1: build the boot image for the
  new path before rebooting.
- Root: Fold shell6 userdata image (`fastboot flash userdata`), then the alpha2 commit by static
  delta + `ostree admin deploy` + `root.a` (same as the Fold OTA path).
- `compose/compose-on-phone.sh`: layers RPMs from main's pins (CI aarch64 artifacts) on the base commit
  on the phone and deploys it; presets the app host units, adds the waydroid-container ordering drop-in
  and the Android image payload.
- `system/luma-tokay-ims-watchdog.*`: restarts ModemManager and the radio when IMS has not registered
  3 minutes after ModemManager started (monotonic time; calls mode only; at most 5 per boot).
- `system/50-luma-tokay-wifi-powersave.conf`: NetworkManager drop-in (`/etc/NetworkManager/conf.d`),
  Wi-Fi power save off; with it on, the BCM4390 stopped passing traffic for hours while associated.
- `system/60-luma-tokay-aoc-quantum.conf`: PipeWire drop-in (`/etc/pipewire/pipewire.conf.d`), minimum
  quantum 1024; Android audio drove the graph to 32-frame quanta and the AoC speaker PCM stopped recovering.
- `system/60-luma-tokay-thermal.rules` + `60-luma-tokay-x4-cap.conf` (tmpfiles): CPU and GPU thermal zones on
  step_wise (power_allocator held the X4 at 700 MHz at 53 C); X4 capped at 2.363 GHz, the fastest OPP within the 1.2 W sustainable budget (98 C uncapped).
- `system/luma-tokay-aoc-audio-watchdog.*`: the AoC speaker PCM never recovers from an underrun; on
  PipeWire's "snd_pcm_avail after recover" it restarts the owner's PipeWire and Android's audioserver.
- `stopgaps/`: `mobile-mode-nm-nudge.py` (data switch asks NetworkManager for the connection when it does
  not autoconnect; also in the initramfs modem input), `daemon-phone-theme.py` and
  `daemon-gnome-lock.py` (prairie-core-apps 1.luma.126; fixed in 1.luma.127).
- `tokay-ssh.sh`: root SSH over the Pixel 9's own USB NCM link by IPv6 link-local, Wi-Fi fallback.

## Verified on hardware (luma-tokay-v20, gnome-shell 1.luma.147)

Standalone boot from boot_a, Mobile presentation, Wi-Fi (BCM4390), Bluetooth, AoC audio, S5400
modem: incoming and outgoing calls (answer from the lock screen), SMS and MMS out, eSIM mobile data
and calls/data mode switching. Prepared app host launches (Clock 0.6 s). Android: SurfaceFlinger
GLES Mesa Mali-G715 MC7 (Panfrost) 26.3, `/storage/emulated` mounted, network validated, one
system_server start, TikTok and X full screen from their launcher entries.

Not verified: SMS/MMS in, camera, suspend, GNSS, sensors. Display mode is 60 Hz only.

## Luma ARM image (arm1)

The Pixel 9 installs the nightly's Luma ARM image (the same file for every ARM phone) to `userdata` and its own boot
image to `boot_a`. `make-arm1-inputs.sh MAIN_CHECKOUT` derives `tokay-luma-initramfs-arm1` from the Alpha 1 inputs:
it adds the shared OSTree boot resolver from main (`scripts/mobile/common/initramfs`) and keeps `/boot` on LumaRoot.
`build-tokay-arm1.sh` builds the boot image with `ostree=/ostree/root.a`; the resolver points that slot link at
ostree's default deployment on every boot, so one boot image serves every nightly, `rpm-ostree upgrade` and rollback.
The Pixel 9 files (hook 86) still come from the boot image, so the OS commit has nothing device-specific.
`build-tokay-arm1-dev.sh` is the same with the lab SSH key, for testing only.

## arm2

`build-tokay-arm2.sh` / `-dev` = arm1 + `CHR_DEV_SG`. The UFS RPMB well-known LUN then gets a `/dev/sg*` node,
which Trusty secure storage needs (`luma-trusty-storageproxy -t ufs -r /dev/sgN`, as stock's `storageproxyd -r /dev/sg1`).
Trusty KeyMint keeps its state there (docs/design/keymint-broker.md on main). Same initramfs inputs as arm1.

arm2 also sets the boot patch level (`PROBE_BOOT_PATCH=auto`: the first day of the build's month, UTC; as the boot header's `os_patch_level` and the AVB
property `com.android.build.boot.security_patch`). Without it the bootloader hands Trusty KeyMint
`boot_patchlevel 20000000`, which Google's RKP server rejects as an invalid date. `probe/build-tokay.sh` is the
luma-build copy of the boot-image build (`pixel9-fold/probe/build-tokay.sh`), now tracked here.

## arm3

`build-tokay-arm3.sh` / `-dev` = arm2 on kernel branch `luma/tokay-fg-model` (`luma/tokay-aoc-xrun` +
`patches/linux-zumapro/tokay-fg-model`): the battery percentage comes back after the battery ran flat.

The MAX77779 fuel gauge keeps its battery model in RAM. A flat battery wipes it (`Status` POR), and the driver only
reported that, so UPower showed 0% for good. The driver now loads the model again, as Google's `max77779_fg_model.c` does:

- `zumapro-tokay-battery.dtsi` has Google's six models for this phone, value for value. The battery ID byte in the pack's
  EEPROM (offset 0x17) selects one. An ID that is not listed loads nothing.
- Learned capacity, resistance and cycle count come from the EEPROM (0x42, CRC-8 checked, and 0x5a). The EEPROM is
  `read-only` in the device tree. The gauge's NVM and the charger are not written either.
- Every register is read back before the reset flag is cleared. After five failed loads the driver stops trying.
- With no model loaded the capacity is estimated from voltage, current and temperature, and `capacity_error_margin` reads 20.
  `echo 1 > /sys/module/max77779_fg/parameters/force_estimate` shows the estimate on a working phone.

Only `zumapro-tokay.dtb` changes: the comet, caiman, komodo and tegu device trees build byte for byte as before.
Those phones have the same gauge and driver. They need their own model tables; until then they get the estimate.

The charger has no profile for this phone, so it stays at its safe defaults (4.2 V). The battery is a 4.5 V one: expect a
full charge to stop below 100%. arm3 does not change charging; arm4 does.

Tests: `CONFIG_BATTERY_MAX77779_KUNIT_TEST` (a register model of the gauge).

## arm4

`build-tokay-arm4.sh` / `-dev` = arm3 on kernel branch `luma/tokay-arm4` (`luma/tokay-fg-model` +
`patches/linux-zumapro/tokay-arm4`):

- Updates: the command line, taken over from the Comet bring-up, masked `greenboot-set-rollback-trigger`,
  `greenboot-healthcheck` and `luma-update-boot`. `ostree-finalize-staged.service` requires the first one, so no update
  could be staged ("The update couldn't be prepared"). The masks are gone; the health checks run and the boot counter
  works with the initramfs resolver.
- `SQUASHFS_XATTR`: since nightly 20261223.2 Android is a system extension image with SELinux labels; without this the
  kernel refuses to mount it and Android is missing. Also the other squashfs and EROFS decompressors and fs-verity.
- Connection-tracking helpers and flow tables: firewalld's default zone uses the NetBIOS helper, and without it the whole
  ruleset failed to load.
- Charging: Google's temperature bands for this phone, under the driver's ceilings of 1.5 A in, 1 A to the battery and
  4.40 V (before: 500 mA, 467 mA, 4.20 V from any charger). 4.40 V is below the vendor's 4.48 V, so a full charge
  reads less than 100%. The gauge reference is `maxim,battery-gauge` (was `maxim,battery-temperature-supply`, which the
  driver core took for a regulator: charger and gauge waited for each other).
- System suspend: the six fixes of `luma/comet-sleep` (PCIe links, USB PHY, power domains, charger poll, watchdog).
  Suspend itself is still masked on the command line.
- Modem: a crashed CP goes offline and is reported instead of being nudged for two minutes.

## arm5

`build-tokay-arm5-dev.sh` = arm4 on kernel branch `luma/tokay-arm5` (`luma/tokay-arm4` + `patches/linux-zumapro/tokay-arm5`),
without the sleep masks. Suspend-to-idle only; "deep" hangs, the PMU sleep setup is missing.

- Alarms: the main PMIC is an S2MPG14 on SPI 74 with its own register map; before, no RTC alarm fired. The clock is
  written back to the PMIC.
- Sleep: the modem driver rang a doorbell on the PCIe link after the root complex had powered its PHY off (hard lockup
  in `s5xxx_suspend_noirq`). It now suspends before the root complex and parks the link itself, and the PCI core keeps
  its hands off the parked endpoint. UFS goes to level 5, its link did not leave hibern8.
- Sleep that a wakeup aborts with the screen dark (patch 0020): the S2MPU driver wrote to the DPU's unit without power
  in `resume_early`, which stops the SoC until the watchdog. The modem wakes the system often in the first minutes.
- Wi-Fi (patches 0018, 0019, 0021): after about one resume in 150 the firmware never answers again. The driver now takes
  three commands without an answer, or a missing D3 acknowledge, as a dead firmware and reloads it. Test: clear the
  chip's bus master bit for 9 s; back online 27 s later.
- X4 (patch 0022): the device tree leaves everything above 2.363 GHz to `cpufreq/boost`, which is off. The tmpfiles cap
  comes 11 s into the start, and a warm phone reached the 115 C trip before it.
- `system/luma-tokay-sleep-guard.sh`: two failed wakes in a row and the next boot keeps sleep off and says so.
- Vibration: CS40L26A at 0x43 on `hsi2c_9`. The driver does not run the motor without the protection (`svc`) and
  limiter (`dvl`) tuning. The initramfs carries `cs40l26.wmfw`, `cs40l26.bin`, `cs40l26-svc.bin` and `cs40l26-dvl.bin`
  in `usr/lib/firmware`, taken from this phone's own vendor image: Comet's `.bin` files are tuned for another motor.
  `luma-tokay-haptics.sh` reads the factory calibration from persist (read only) and hands it to the driver;
  `google,tokay.json` is feedbackd's theme for this phone.
- `luma-tokay-sleep-guard.sh enter`: a line that never registered on this phone does not wake it (the modem retries every
  5 to 15 s); its radio stays on for emergency calls. Needs patch 0015.
- Panel (patch 0016): sleep-in at screen-off, 118 to 5 mW on its rail; needs two frames of patience before it.
- `luma-tokay-after-sleep.sh`: the AoC forgets its sensor clients in system sleep; the two sensor modules are loaded again.
- `luma-tokay-usb-power.sh`: the USB-C port powers accessories it can see on the bus, not a switched-off laptop.
- A panic restarts the installed OS (`luma.diag_panic=0`) and a hard hang is ended by the 60 s watchdog; both used to wait
  in fastboot or forever.

- Start-up reliability (patch 0023): with its device tree inside the Image, the kernel wrote page-table entries over
  itself at every start: 0xa00 bytes at Image+0x1800000. It was not the bootloader. `.luma-clobber-guard` stays in the
  initramfs for one release more, as a tripwire: `journalctl -k -g luma-image-guard` says untouched or CHANGED.
  `probe/check-image-start.py` starts every built Image in an emulator and fails the build if it writes over itself.

### Slots

The first bootloader stage picks the slot from the UFS boot LUN (`bBootLunEn`, 1 = A, 2 = B) and moves the `active` bit
in devinfo to match; writing devinfo alone switches nothing. A slot that is not marked successful has its `retry_count`
taken down before each boot. At zero the bootloader goes back to the other slot if that one is marked successful (boot
LUN included), else to fastboot. One try of a new image without a computer: write it to the other `boot_x`, set that
slot to retry 1 and not successful, switch the boot LUN, restart. `/var/lib/luma-tokay/slot-hold` keeps hook 78 from
marking the slot good while it is on trial.
