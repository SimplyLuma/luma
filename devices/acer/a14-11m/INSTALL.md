# Luma on the Acer Aspire 14 AI (A14-11M)

An install USB for the Acer Aspire 14 AI A14-11M with the Snapdragon X
(X1P-42-100) chip. It runs the same Luma as every other ARM computer, plus a
kernel and device tree for this laptop.

- Image: `Luma-AcerAspire14AI-A14-11M-20261204.2.iso`
- SHA-256: `35f880cff4a6cff849ed621852c1c598f8f4d0937d07f1f0f87206a3ad44ecd8`
- Luma: ARM nightly 20261204.2. After installing, Luma updates itself on
  the normal nightly channel.
- Kernel: Linux 7.3 with the Snapdragon X patches Luma uses on the Surface
  Pro 12, plus this laptop's device tree
  ([SimplyLuma/linux](https://gitlab.com/simplyluma/linux) tag
  `luma-kernel-7.3.0-1.luma.acera14.fc44.aarch64`, branch `purwa`). Kernel
  updates come from the signed device repository
  `https://dl.simplyluma.com/os/devices/aarch64/acer-a14-11m/`.

**This laptop has not run Luma yet.** The device tree was written from the
laptop's own hardware tables and has started an Aspire 16 AI (the same board
in a bigger case); nobody has started it on an Aspire 14 yet. Expect rough
edges, and keep anything important backed up.

## What you need

- A USB stick of 8 GB or more (it gets erased).
- Windows still on the laptop for the first step (see below), or the Acer
  driver files on a second USB stick.
- About an hour.

## 1. In Windows, before you start

Luma needs a few of this laptop's own files from Windows: the battery and
USB-C controller program, the graphics security file and the Wi-Fi settings
file. Acer and Qualcomm don't allow anyone else to hand these out, so the
installer copies them from your Windows drive the moment it starts, before
it changes anything. For that it must be able to read the drive:

1. **Turn off device encryption.** Settings > Privacy & security > Device
   encryption > Off (on some versions: Settings > System > About > Device
   encryption). Wait until it says it is off; this can take a while.
   If you plan to keep Windows, you can turn it back on later.
2. **Turn off Fast Startup:** Control Panel > Power Options > "Choose what
   the power buttons do" > "Change settings that are currently unavailable" >
   untick "Turn on fast startup" > Save.
3. **Keep Windows, or not.** To keep it, open Disk Management, right-click
   C:, "Shrink Volume" and free at least 64 GB. To replace it, do nothing
   here: the installer can erase the whole disk after it has copied the files.
4. Shut down with **Shift + Shut down**.

## 2. Firmware settings

1. Turn the laptop on and press **F2** right away to open the setup screen.
2. In **Boot**, set **Secure Boot** to **Disabled** (you may first need to set
   a supervisor password under Security; you can clear it again afterwards).
3. Make sure **F12 Boot Menu** is **Enabled**.
4. Press **F10** to save and exit.

## 3. Write the USB stick

Check the download first. It must print the SHA-256 above.

- Linux/macOS: `sha256sum Luma-AcerAspire14AI-A14-11M-20261204.2.iso`
- Windows (PowerShell): `Get-FileHash .\Luma-AcerAspire14AI-A14-11M-20261204.2.iso`

Write it with **balenaEtcher**, **Luma Imager** (Make a Startup Drive >
Choose an Image File) or `dd`. With **Rufus**, choose **"Write in DD Image
mode"** when it asks; ISO mode leaves out a part the stick needs.

## 4. Install

1. Plug the stick into a **USB-A port** (the rectangular one). The installer
   keeps the battery/USB-C controller off, so USB-C ports may not see the
   stick.
2. Turn the laptop on and press **F12**. Pick the USB stick.
3. The Luma menu opens with **"Install Luma ... on Acer Aspire 14 AI"**
   selected. Press Enter, or wait 5 seconds.
4. Install as usual. No Wi-Fi is needed: everything comes from the stick.
5. At the end the installer adds the Acer kernel and your firmware files
   (a minute, shown as post-installation). Restart and remove the stick.

## 5. First start

Luma starts into its setup. The battery, USB-C and Wi-Fi need the files from
Windows; if they were copied, they work from the first start.

A few minutes after you are online, Luma moves itself onto the normal update
channel in the background (it keeps the Acer kernel, which then updates
from the Acer device repository). This takes effect the next time you
restart; nothing to do. To check: open Terminal and run
`rpm-ostree status`. After a restart the first entry follows
`luma:luma/1/aarch64/nightly` and lists `kernel-acer-a14-11m`.

### If the firmware files were not copied

Wi-Fi, battery level and USB-C stay off without them. Check with:

```sh
luma-acer-a14-firmware --status
```

- **Windows is still on the disk** (for example, it was encrypted during the
  install): turn device encryption off in Windows, start Luma again, and run
  `sudo luma-acer-a14-firmware`. Then restart. Luma also tries this by itself
  at every start until it has the files.
- **Windows is gone:** on any computer, download Acer's drivers for the
  "Aspire A14-11M" from acer.com (Support > Drivers and Manuals), unpack
  them (7-Zip opens the .exe and .zip files) into a folder named
  `luma-firmware` on a USB stick, plug it in, and run
  `sudo luma-acer-a14-firmware --from /run/media/$USER/<stick>/luma-firmware`.
  Then restart. You need a wired network or a USB tether until then.

## What works

Not yet tried with Luma on a real Aspire 14. From the device tree author's
test on the Aspire 16 AI (same board) with another distribution:

| Expected to work | Notes |
|---|---|
| Screen, brightness keys, keyboard | |
| Touchpad, lid | untested on the Aspire 16 too |
| Internal NVMe disk, both USB-A ports | |
| USB-C ports, charging | need the firmware files |
| Battery level | needs the firmware files |
| Bluetooth | |
| Wi-Fi | needs the Wi-Fi settings file from Windows (`bdwlan_wcn785x_2p0_ncm825.elf`) |
| Graphics acceleration | needs the firmware files |

| Not working | Why |
|---|---|
| Camera | Linux can't drive the camera on this chip yet |
| Speakers, microphones, headphones | left off on purpose until Acer's speaker settings are known (wrong settings can damage speakers) |
| AI accelerator (NPU), DSP compute | Qualcomm's DSP interface (fastrpc) doesn't work on these laptops yet |
| HDMI | untested; may stay dark |
| Fan and temperature readout | no Linux driver for Acer's controller |
| Suspend (lid close) | untested |
| Secure Boot | must stay off |

## If something goes wrong

- **Black screen at the Luma menu or right after it:** restart, open
  Troubleshooting and pick "install in basic graphics mode".
- **The laptop restarts by itself while starting the installer:** pick
  "install with boot messages on screen" and take a photo of the last lines.
- **The installer stops with an error:** it saves a log on the USB stick
  (folder `luma-logs`). Send that file, or a photo of the screen.
- **The installed system doesn't start:** press F12 and check that "Luma" is
  first; Acer's setup screen (F2) can also set the boot order.
- **Windows asks for a BitLocker key:** device encryption was still on. The
  key is at https://account.microsoft.com/devices/recoverykey.

## Credits and sources

- Device tree: birkskyum, draft for the Acer Aspire 14 AI and 16 AI
  (https://gist.github.com/birkskyum/f4cfc5f07ff54c6a20b43f2c514bcfc1,
  revision 0787d1d3d4, BSD-3-Clause), from the Ubuntu Concept Snapdragon X
  thread; built on the upstream Asus Zenbook A14 tree (Qualcomm, Aleksandrs
  Vinarskis), with advice from Jens Glathe. Luma's changes: no ThinkPad T14s
  compatible (the kernel lists this laptop for UEFI variables instead) and no
  TCSR reference supplies (not in Linux 7.3).
- Firmware copy: the same method as Ubuntu's `qcom-firmware-extract`
  (Tobias Heider, Canonical), plus the Wi-Fi board file named by birkskyum.
- Firmware boot entry quirk and TPM wait: reports from the Acer Swift Go 14
  owner in the same thread.
