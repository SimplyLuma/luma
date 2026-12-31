<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Realme 6 Pro (reatoll)

Experimental profile for the 2020 Realme 6 Pro, RMX2061 (Qualcomm SM7125,
Snapdragon 720G). This is a development Beta runbook, not a final 1.0 release,
publication approval, complete static-pass claim or hardware-qualification
claim. The f1r2 kernel/module static evidence and clean packaging rehearsal
passed only under Davide's approved GNU-build-ID-only exception; byte
reproducibility is false. The official debug image, repository lifecycle,
deployment and hardware gates remain pending. The current integration branch is merge/reatoll-beta2. Exact frozen heads,
package versions, config hashes and artifact hashes are recorded in the
[R13+R7 Beta record](../../../docs/mobile/reatoll-r13r7-beta1.md), the merged
kernel recipe pins in this guide and the external provenance bundle; never
substitute a hash from a different lineage.

DBG-USB-SERIAL-01 intentionally provides a passwordless root shell over
physical USB. Keep the phone physically controlled and SELinux enforcing. The
debug image and luma-reatoll-debug package are not for a public or final image.

## Requirements

- A Realme 6 Pro (RMX2061) with an unlocked bootloader. Unlocking is done
  with Realme's official unlock procedure and wipes the phone; Luma does not
  provide or bypass it.
- A host with `fastboot` (the `android-tools` package) and a USB-C cable.
- The generic phone userdata image of an ARM build, plus this device's kit:
  a boot image and the device kit sparse image. No DTBO image is used; the
  phone's stock DTBO partition must remain untouched.

## Back up first

The install rewrites `userdata` and, in place, `boot`. It never writes
`dtbo`, `bootbak` or `dtbobak`; stock DTBO must remain at md5
`2f329d4db1202b78162f5e6de70fa3a1`. Copy anything you want to keep before
starting.

## Installing

1. Boot the phone to the bootloader: power it off, then hold Volume Down
   while plugging it into the host. `fastboot devices` must list it.
2. Write everything in one pass, in this order:

```console
fastboot -S 8M flash userdata luma-nightly-<build>-aarch64-disk.sparse
fastboot -S 8M flash userdata luma-realme-reatoll-kit.sparse
fastboot -S 8M flash boot luma-realme-reatoll-boot.img
fastboot reboot
```

   `userdata` receives the OS image and then the device kit (the signed
   device repository the first boot layers), and `boot` receives the boot
   image (kernel, device tree, initramfs). Every flash command requires
   `-S 8M` for this bootloader. `dtbo` is never flashed or blanked: it must
   remain stock (md5 `2f329d4db1202b78162f5e6de70fa3a1`).

   The schema and `build-device-kit.py` flash-step generator accept this exact
   optional `-S 8M` prefix and preserve it in generated commands; other sizes,
   option positions, and preserved partitions are rejected. The validator and
   generator also require `reboot` to be the single final step and complete
   `userdata` → `kit` → `boot` ordering, including rejection of a userdata/kit
   swap. Guide scanning conservatively detects preserved-partition writes with
   other options, case/variable forms, shell continuations, slot suffixes, and
   broad `flashall`/`update` writes. It can flag literal dangerous examples even
   in prohibitions, so do not copy such commands into this guide. Generic
   positive and negative tests cover these rules. A full signed-repository kit build and
   an actual phone flash remain external release/hardware gates.

Never use `fastboot boot` or `fastboot continue` on this device. After
`fastboot -S 8M flash boot ...`, start the written image with `fastboot reboot`
as above. This follows the confirmed safe phone procedure and the beta kit's
stated laws; the external kit owner must align its examples separately.

## Artifact identity and deployment rules

- Boot image: the release boot image lineage (currently the K3 7.2.15-luma1-reatoll+ image); a
  debug variant carrying the DBG-USB-SERIAL-01 early hook is a separate
  development-only image, never the default flash target.
- Kernel outputs: the local K3 kernel-modules recipe (reatoll1.24 lineage)
  pins the accepted module head, config and manifest; the exact Image.gz, DTB
  and module hashes are recorded in the kit SHA256SUMS at build time. The
  superseded f1r2 Image.gz/DTB pins are historical evidence only.
- Module manifest: packaging/rpm/kernel-modules-luma-reatoll-1.24.modules.sha256
  (the active recipe manifest); the r13r7-beta1 manifest is historical
  evidence only.
- Clean packaging rehearsal passed on 2026-12-21 from independent frozen
  exports. These are local verification artifacts, not installed or published
  outputs:
  - kernel-modules-luma-reatoll RPM SHA-256
    3b1c7c9d46cd2295cca906dac27705f75879fdd1129abff1825fc7e69743bc0b
    (183,369,280 bytes), SRPM SHA-256
    b6c742d9c662cb159b7e25dfadcc88ec827d9b7a89934d5cf67ad94e6b37c50e
    (188,224,286 bytes).
  - luma-reatoll-platform RPM SHA-256
    a27a5510ed250c71f994dc3ad01a8ae66440114101aa5ffaec44343efbad6772
    (239,421 bytes), SRPM SHA-256
    6149065035cf3c5b25104ed8aa9885236a88d21f1cdc3cfa3100280c9affe835
    (243,681 bytes).
  - Development-only luma-reatoll-debug RPM SHA-256
    cafe84253c9fce4926cb1bbd2ee26e8217cb9add497218f50a8ff598bfc8c2bb
    (10,425 bytes), SRPM SHA-256
    06bf00e1e06583839a3661428781e609df59230716e05dcd0fc82d16e1c77b28
    (16,543 bytes).
  Independent module RPM and SRPM payloads each matched all 820 f1r2 regular
  files, including 806 modules, with empty hash diffs and no extra files,
  symlinks or boot artifacts. All six packages read back against the external
  SHA256SUMS on the build host.
- Build comparison status: repeatably buildable; loaded Images are identical
  except the 20-byte GNU build-ID descriptor; byte reproducibility is false.
  f1r1 Image.gz d65726d03124d26e86d0c3c85ba116fe92100d55c8840a2fa383796aa3365b0d
  is comparison evidence only, never a substitute for the selected
  merged-recipe outputs.
- Changed packages: kernel-modules-luma-reatoll and luma-reatoll-platform.
  luma-reatoll-debug is a separate, explicit development-only transaction and
  is deliberately absent from the default device.toml install list.
- Except for the explicitly reviewed module-only reatoll1.24 camera fix,
  Image, DTB and modules must come from the same frozen Linux head, resolved
  config, compiler and signing setup. That exception keeps the running Image/ABI
  unchanged and does not flash boot. Check every artifact against the external
  SHA256SUMS and every module against the new manifest before deployment.
- The boot builder must verify the pinned original donor and registered cleaner,
  remove only the reviewed nested r.cpio, and report the cleaned cpio/ramdisk
  hashes recorded in the Beta guide. For a debug Beta image it must also fail
  closed on any helper, hook, Image.gz, DTB or compressed g_serial hash mismatch.
  Never substitute an uncleansed donor ramdisk; the original is evidence, not a
  flash candidate. Artifact pins from a superseded kernel head are not valid.
- Change one cause per reboot. The D2 DTS and ADSP userspace changes are one
  coordinated cause and must be staged together. Debug-package activation is a
  later, separate cause. Never reboot between staging a matched module set and
  flashing its matching boot image.
- Mask luma-updated.timer and luma-updated.service before composes and keep
  them masked through the post-boot gate. Do not let the updater consume or
  pre-empt a qualification deployment.
- Use fastboot reboot, never fastboot boot or fastboot continue. Use -S 8M and
  the exact fastboot serial. Never kill a running flash.

The device kit repository is development-signed while the port is
experimental. A base image without the updated `luma-update` refuses that kit:
kit signatures are verified against the Luma OS Release key. Do not bypass the
signature gates with a manual `rpm-ostree install` of repository packages.

The updated source supports the explicit experimental opt-in documented in
`docs/devices/reatoll/DEV-KEY-OPT-IN.md`; deploying that RPM and opting in are
separate, later authorized operations. The dev public keys use separate
`luma-dev` paths and a root-owned `device-kit-dev.conf` naming
`realme/reatoll`, `tier=experimental`, and `allow_dev_key=true`. Never replace
or augment `/etc/pki/ostree/luma-release.gpg` with the development key: that
keyring verifies OS commits, summaries, and updates from the ARM nightly.

After the updated RPM and explicit opt-in are deployed, `luma-device-layer`
checks the kit, repository metadata, packages, and HTTPS repository with the
same signer context and logs development-key use. Verify the staged NEVR and
payload hashes before rebooting. Opt-out also requires removing the dev key
from the persisted repository's `gpgkey`; see the opt-in runbook.
While the port is not adopted and no signed kit repository exists yet, apply
the kit packages by hand, the way the porting guide prescribes: copy the kit
repository onto the phone, install the packages in a single `rpm-ostree
install ./luma-device-kit/repo/Packages/*.rpm` transaction, and reboot once.
If the serial console is needed, flash the debug image variant to `boot`,
start it with `fastboot reboot`, then reflash the release image to `boot`
and restart before continuing. Never replace
`/etc/pki/ostree/luma-release.gpg` with the development key: that keyring
verifies OS updates from the ARM nightly, and the first start applies a kit
automatically only once Luma adopts the port and signs its repository.

1. Boot the current image normally. Record uname, installed packages, both
   ostree deployments, SELinux state and the current boot/bootbak hashes.
   Davide must confirm the current display and critical baseline behavior
   before the pair is called known-good. Save the evidence outside git:

```bash
EVIDENCE=$(mktemp -d "$HOME"/reatoll-beta2-evidence/deploy-XXXXXX)
ssh -i "$KEY" "$PHONE" 'uname -a; rpm -q kernel-modules-luma-reatoll luma-reatoll-platform; rpm-ostree status; getenforce' | tee "$EVIDENCE/baseline.txt"
ssh -i "$KEY" "$PHONE" 'rpm -V kernel-modules-luma-reatoll luma-reatoll-platform || true' | tee "$EVIDENCE/package-verify.txt"
```

   Do not clean up the previous deployment: it is part of the matched rollback.

2. Mask the updater and verify the mask:

```bash
ssh -i "$KEY" "$PHONE" 'systemctl mask luma-updated.timer luma-updated.service; systemctl is-enabled luma-updated.timer; systemctl is-active luma-updated.service'
```

3. Read back both actual 64 MiB boot partitions from the running phone. These
   are new files, never overwrites of an earlier rollback image:

```bash
set -euo pipefail
for part in boot bootbak; do
  ssh -i "$KEY" "$PHONE" "dd if=/dev/disk/by-partlabel/$part bs=4M status=none" > "$EVIDENCE/$part.readback.img"
  test "$(stat -c %s "$EVIDENCE/$part.readback.img")" -eq 67108864
done
sha256sum "$EVIDENCE/boot.readback.img" "$EVIDENCE/bootbak.readback.img" | tee "$EVIDENCE/readback.sha256"
gzip -1 -k "$EVIDENCE/boot.readback.img" "$EVIDENCE/bootbak.readback.img"
```

   Record whether the two images are identical, but do not require it. Keep
   the uncompressed boot readback for an emergency reflash of boot only;
   bootbak is never written, so its readback and the compressed copies are
   archival. A missing, short or unconfirmed readback stops deployment.

## Fresh install (erases userdata)

This path requires separate exact approval because it erases userdata. It is
not part of an in-place update. A fresh install must work without removing a
legacy serial unit, editing /etc shadows or applying any other hand fix; a
requirement for such a fix blocks the fresh-install gate.

1. Back up user data and complete the readback-first procedure. Enter the
   bootloader and set SERIAL to the one device listed by fastboot devices.
2. Write the images in this exact kit order:

```console
fastboot -S 8M -s "$SERIAL" flash userdata luma-nightly-<build>-aarch64-disk.sparse
fastboot -S 8M -s "$SERIAL" flash userdata luma-realme-reatoll-kit.sparse
fastboot -S 8M -s "$SERIAL" flash boot luma-realme-reatoll-boot.img
fastboot -S 8M -s "$SERIAL" reboot
```

   userdata receives the OS and then the device kit. Only boot is written:
   the stock bootbak/dtbobak pair stays untouched as the hardware rollback,
   and rollback on this Beta is the previous ostree deployment plus its
   external readback image, never a stock-partition write. The boot image
   carries the complete DTB and the stock DTBO partition must remain untouched
   (md5 2f329d4db1202b78162f5e6de70fa3a1). The reatoll ABL rejects fastboot
   boot; fastboot reboot starts the image just written. Do not use fastboot
   continue, which tries to load the empty recovery partition.

3. Before adoption, the device repository is development-signed and the base
   OS Release key does not automatically trust it. Apply the default package
   set listed in device.toml from the kit repository using the porting guide's
   manual rpm-ostree flow. Never replace /etc/pki/ostree/luma-release.gpg with
   the development key. Keep luma-reatoll-debug outside that default set;
   install it explicitly only when starting the separate DBG-USB-SERIAL-01
   qualification step below. Reboot once after the package transaction.

4. Verify repository metadata and its detached signature, the exact package
   payload hashes, display/touch, USB networking and the critical hardware
   matrix. Repeat those tests after the debug package is installed. No fresh
   install is passed while any hand-applied phone fix is required.

## In-place Beta update (preserves userdata)

Complete all static gates and the readback-first backup first. Assign final
package versions only from the frozen provenance record. The placeholders below
are exact RPM basenames copied from that record, not versions to guess.

### 1. Stage coordinated D2, platform and matched modules

Copy the new module and platform RPMs to /var/tmp, verify their hashes on the
phone, mask the updater, and compose one transaction. Repeated --uninstall is
required by the historical package-version ordering; a plain upgrade is not
allowed. The phone's rpm-ostree accepts the repeated option, but the transaction
must still exit zero and show both requested changes before continuing.

```bash
MODULE_RPM=<exact-module-rpm-basename>
PLATFORM_RPM=<exact-platform-rpm-basename>
scp -i "$KEY" "$MODULE_RPM" "$PLATFORM_RPM" "$PHONE":/var/tmp/
ssh -i "$KEY" "$PHONE" "sha256sum /var/tmp/$MODULE_RPM /var/tmp/$PLATFORM_RPM; rpm-ostree install --uninstall=kernel-modules-luma-reatoll --uninstall=luma-reatoll-platform --idempotent /var/tmp/$MODULE_RPM /var/tmp/$PLATFORM_RPM"
ssh -i "$KEY" "$PHONE" 'rpm-ostree status; rpm-ostree status --json' | tee "$EVIDENCE/pending-d2-modules.json"
```

Use the pending checksum from rpm-ostree status --json, never directory order.
Before rebooting, independently verify that the pending deployment contains
both new package payloads, the D2 /dev/fastrpc-adsp service mapping, unchanged
/dev/fastrpc-sdsp mapping, and every module hash in the new manifest. If either
package is missing or the transaction failed, stop; do not flash or reboot.

### 2. Flash the matching image to boot

With the matched pending deployment staged, enter fastboot and write the exact
new image to boot only. There is no intermediate OS reboot.

```bash
ssh -i "$KEY" "$PHONE" 'reboot bootloader'
fastboot devices
SERIAL=<exact-fastboot-serial>
fastboot -S 8M -s "$SERIAL" flash boot luma-realme-reatoll-boot.img
fastboot -S 8M -s "$SERIAL" reboot
```

For the early serial gate, open the host port before the reboot with sudo screen
/dev/ttyACM0 115200. During the registered two-second window, send
DBG-USB-SERIAL-01-PING and require
DBG-USB-SERIAL-01-EARLY-OK:DBG-USB-SERIAL-01-PING. With no input, the hook must
log that it is continuing and boot unattended. This is a hardware test, not a
claim inferred from the image unpack.

### 3. Read back and qualify the booted pair

After SSH returns, read back both partitions again: compare the boot readback
byte for byte with the deployed release boot image, and confirm bootbak is
unchanged from the pre-deployment readback. Record uname, package versions,
the booted ostree checksum and complete logs. Require all of the following before calling
the deployment a static-to-hardware candidate:

- getenforce reports Enforcing, not Disabled or Permissive.
- The running kernel release and every installed module match the new manifest;
  there are no oopses, ABI mismatches or unexpected failed units.
- /dev/fastrpc-adsp and /dev/fastrpc-cdsp have the intended non-secure D2
  behavior; ADSP root-PD and SSC are active; SDSP remains
  /dev/fastrpc-sdsp. Audio, sensors and CDSP checks pass.
- Display, touch, cutout/safe areas in all four rotations, USB NCM and SSH,
  charging/battery and the other applicable rows in the [R13+R7 Beta record](../../../docs/mobile/reatoll-r13r7-beta1.md) pass on the
  exact deployed hashes.

Keep the updater masked until the required post-boot gate is complete. Real
calls/SMS and audible listening tests still need separate explicit approval,
Davide present, the local SIM and the owner's number only.

### 4. Activate persistent DBG-USB-SERIAL-01 separately

The debug boot image already carries the registered early hook and helper. The
RPM adds only the persistent helper unit and serial getty. Do not combine this
package transaction with the kernel/D2 reboot above.

On an update from the old dirty phone state, first record and back up any
legacy shadow, then remove it. The currently observed disabled unit contains
the old modprobe g_serial and SysRq flow and must not be allowed to compete
with the registered configfs helper. Fresh installs must never need this step.

```bash
ssh -i "$KEY" "$PHONE" 'set -e; b=/root/etc-shadow-backup/pre-beta2-legacy-serial; mkdir -p "$b"; for f in /etc/systemd/system/luma-serial-console.service /etc/sysctl.d/99-sysrq-wedge.conf; do if [ -e "$f" ]; then sha256sum "$f"; cp -a "$f" "$b"/; rm -f "$f"; fi; done; systemctl disable luma-serial-console.service 2>/dev/null || true; systemctl daemon-reload; sysctl -w kernel.sysrq=16'
```

Install the exact debug RPM as a new, separate cause and reboot:

```bash
DEBUG_RPM=<exact-debug-rpm-basename>
scp -i "$KEY" "$DEBUG_RPM" "$PHONE":/var/tmp/
ssh -i "$KEY" "$PHONE" "sha256sum /var/tmp/$DEBUG_RPM; rpm-ostree install --idempotent /var/tmp/$DEBUG_RPM"
ssh -i "$KEY" "$PHONE" 'rpm-ostree status'
ssh -i "$KEY" "$PHONE" 'systemctl reboot'
```

After full boot and again after a second reboot, require all of these:

- /dev/ttyGS0 is a real character device, not a regular-file placeholder, and
  the host enumerates the expected /dev/ttyACM* node.
- g1 still uses a600000.usb; acm.GS0 and ncm.usb0 are both linked in c.1;
  /sys/kernel/config/usb_gadget/g1/functions/acm.GS0/port_num reads literal 0.
  The instance name alone does not select or prove ttyGS0.
  luma-reatoll-debug-usb-serial.service and serial-getty@ttyGS0.service are
  active. Kernel logs are readable over the host serial port.
- An actual bidirectional command/response works in the serial getty, for
  example printf 'DBG-USB-SERIAL-01:%s\n' "$(uname -r)" and id -u. Record the
  output and prove uid 0; console= alone is not proof of a shell.
- USB NCM and SSH work simultaneously, with no UDC steal, ACM disappearance,
  UFS stall or witness regression. No pmos.debug-shell, SysRq, watchdog, sysctl
  or host-helper residue has returned.

Host capture is sudo cat /dev/ttyACM0 and the bidirectional terminal is sudo
screen /dev/ttyACM0 115200 on the current host topology. If USB is
intentionally passed to the second host instead, its node is normally root:uucp and sudo is
still required. Archive temporary capture logs with the Beta evidence.

## Updates and matched-pair rollback

After qualification, OS updates use the signed device repository only after
reproducible metadata and detached-signature verification pass. Module updates
always use the explicit remove-plus-install flow required by the historical
package-version ordering. Keep Image and modules matched and the updater masked
during every hardware-changing transaction.

For an immediate previous-deployment rollback while the OS is accessible:

1. Identify the previous known-good ostree checksum and its matching external
   boot.readback.img. Confirm that the previous deployment contains the
   matching modules and platform packages. Keep the updater masked.
2. On the running Beta, stage the previous deployment without rebooting:

```bash
ssh -i "$KEY" "$PHONE" 'rpm-ostree rollback; rpm-ostree status'
```

   rpm-ostree rollback without -r does not reboot. Verify the intended previous
   checksum is selected. Do not reboot yet.
3. Enter the bootloader, flash the readback corresponding to that same
   deployment to boot, and reboot:

```bash
ssh -i "$KEY" "$PHONE" 'reboot bootloader'
fastboot devices
SERIAL=<exact-fastboot-serial>
fastboot -S 8M -s "$SERIAL" flash boot "$EVIDENCE/boot.readback.img"
fastboot -S 8M -s "$SERIAL" reboot
```

4. Read back both partitions, compare boot with the rollback file and confirm
   bootbak is unchanged, and verify the old kernel release, module/platform
   packages, ostree checksum, display and critical hardware behavior. Only
   then restore the updater.

If the Beta fails before SSH is available, do not simply reflash an old image
while the new deployment remains the ostree default: that can create exactly
the kernel/module mismatch this procedure avoids. Keep the phone in fastboot,
select the matching previous deployment through the established LumaBoot rescue
flow, and only then reboot the restored image. If that matching selection cannot
be made and verified, stop for Davide rather than guessing.

Removing luma-reatoll-debug with rpm-ostree uninstall luma-reatoll-debug removes
only the persistent package. Full DBG-USB-SERIAL-01 removal is a separate final
release source change and also requires a non-debug boot image, config/module
review, documentation/test updates and negative hardware checks. Never
resurrect luma-serial-console.service or the old watchdog/SysRq instrumentation.

## What is never written

The phone has no A/B slots: there is one `boot` and one `dtbo`. Only `boot`
is written; stock `dtbo` (md5 `2f329d4db1202b78162f5e6de70fa3a1`) and the
stock `bootbak`/`dtbobak` rollback pair are kept untouched. Never flash
`modemst1`, `modemst2` or `dtbobak`. The identity and calibration partitions
are preserved: `modemst1` and
`modemst2` hold the modem settings including the IMEI, `fsg`, `fsc` and
`persist` hold carrier and sensor data, and the `oppo*` partitions hold
Oplus calibration and reserve data. No Luma step erases or formats any of
them; if a tool asks you to, stop. Luma writes an AVB hash footer on its own
boot image and never changes `vbmeta`.

## Modem identity and the OEM NV partitions

The `rmtfs-reatoll` package (upstream rmtfs 1.3 plus the reatoll patches,
see `patches/rmtfs/README.md` in the luma source repository) serves the
modem's remote filesystem requests. Since the Dec 2026 security fix the
daemon runs with `-r` (`rmtfs-reatoll -r -P -s -v`): all partition backing
is read-only. The standard modem partitions (`modemst1`/`modemst2`, `fsc`,
`fsg`, `study`, `tunning`) are copied into a RAM buffer at open time and
modem writes land in that in-memory shadow only — no code path writes the
block devices, and modem settings no longer persist across reboots (they
did previously, with stock Android `rmt_storage` behavior). Boot-time
restore is intended to re-run on every boot; earlier no-SIM bring-up found
an IMEI readable, but SIM-present persistence is unverified.

The Oplus identity partitions also carry the NV/IMEI backups.
`oppodycnvbk` and `oppostanvbk` are served from a RAM shadow like the
other partitions: the modem reads a copy made once at open time, its writes to them
are discarded, and no code path writes the block devices. When the modem
asks for `/oppo/oem_partion`, the daemon synthesizes the image the stock
firmware expects (container units read at runtime from the two partitions,
plus a trailer whose `dev4` id comes from the SoC serial number, exactly
like the Android `rmt_storage`); this is intended to let the modem restore
the factory-signed IMEI record from its own backup on every boot. The
synthesized image is delivered through the normal shared-memory path and is
never written to disk. **NEEDS MAINTAINER DECISION:** no maintainer hand
review or SIM-present persistence test has been completed; see
`patches/rmtfs/reatoll/REVIEW.md` before production use.

After any modem configuration change, judge registration only after a full
phone reboot. Real-call/SMS/data tests use only the local SIM, only with the
owner present and announced first, and the owner's number only.

## Mobile data (any carrier)

No NetworkManager connection is shipped and no carrier setting or identity data
may be committed. luma-mobile-profile.service runs /usr/sbin/luma-mobile-profile
before NetworkManager and writes
/etc/NetworkManager/system-connections/luma-mobile.nmconnection only when no
profile exists:

- no apn= key: NetworkManager asks ModemManager for the bearer settings
  and ModemManager resolves the APN from its operator database using the
  inserted SIM (auto-APN);
- no sim-id=: the profile is not pinned to one SIM ICCID, so any SIM can
  activate it;
- home-only=true: the profile only activates on the SIM's home network;
  connecting while roaming is a manual user decision (privacy/cost
  policy, Dec 2026);
- autoconnect=false with autoconnect-priority=-100: data does not come up
  on its own after registration; the user activates the connection
  explicitly, and Wi-Fi stays preferred whenever both are up.

Inserting a SIM is all that is needed to have the profile available: after
registration the user activates it manually (e.g. `nmcli connection up
luma-mobile`), and NetworkManager configures the rmnet_ipa0 bearer itself
(the profile exists because this modem leaves the bearer interface
unconfigured after connect; NM applies the carrier IP/gateway/routes).
The generator never overwrites an existing profile, so user edits always
win. If a carrier requires a non-standard APN that ModemManager's database
does not know, set it per-device at runtime:

```console
nmcli connection modify luma-mobile gsm.apn <apn>
```

When testing data, bind ping to the interface holding the bearer IP
(qmapmux0.0@rmnet_ipa0 on this modem), not to rmnet_ipa0 itself.

## Source-built Beta kit packages

Build every RPM in the pinned Fedora 44 AArch64 chroot from the
frozen Luma head and the exact new kernel outputs. Regenerate every Source0
archive during the build and compare its complete file list and content; stale
archives are a hard failure. No source tarball, generated archive, ELF, module,
DTB, RPM or payload-bearing SRPM is committed. SRPMs with payload archives are
local verification inputs only.

For this module-only reatoll1.24 update, the packager accepts the verified
installed-1.23-equivalent K3 modules_install baseline with only the reviewed
s5k3m5 module replaced; the running Image and DTB remain unchanged. It
verifies the complete path list, sizes and SHA-256 manifest before and after
rpmbuild. The independent external module
verifier must additionally check AArch64 ELF, vermagic, ABI, signatures and
clang .comment lineage; rpmbuild alone does not perform those checks. The
expected count is 806 only if the reviewed Beta config preserves that set; any
count or path change needs an explicit explanation. f1r2 independently
reconfirmed exactly 806 modules against its own r13r7-beta1 manifest; that
count is comparison evidence only, and the active recipe manifest is the
acceptance manifest. The camera module keeps the phone-verified s5k3m5
path (the flashed donor DTB binds samsung,s5k3m5 and the running K3
kernel builds s5k3m5.ko; the never-deployed s5k3m5sx rename is reverted),
and g_serial.ko.zst must come from the same build; its selected manifest
row in the active recipe manifest is
e6c1d3720a5ef7bb7c771351429680b52dde6fd806a8b559775b4bfa44df2eb3 (the
debug image separately pins its own g_serial from the recorded debug
lineage).
Config and manifest hashes from a lineage other than the merged recipe are
not Beta acceptance evidence.

For offline fingerprint builds, set LIBFPRINT_SOURCE_ARCHIVE or
FPRINTD_SOURCE_ARCHIVE to a local copy of the official archive. The
libfprint recipe pins official v1.94.9 plus the realme-6-pro-nura R4
goodixqsee text patch and checks all 11 changed files after patching. The
fprintd recipe uses official v1.94.4. The RPMs use the exact base names
`libfprint`, `fprintd`, and `fprintd-pam` required by `device.toml`; the PAM
module is a separate real subpackage built from the same fprintd spec. Old
`libfprint-reatoll` and `fprintd-reatoll` names are provided/obsoleted only
for migration. Recipe filenames retain their device suffix for source
organization. The archived phone 1.2 RPM had base name fprintd despite old
embedded metadata, so no byte identity with that differently-built RPM is
claimed.

The current local camera-module recipe (reatoll1.24) keeps the running K3
Image unchanged. Image source head
7858e675021109dc71d185721594d425f5417ec3
and camera module source head
3829a35b3219c33ecbb6de45d76da51fa71e57b0
are deliberately distinct. The config SHA-256 is
d9965d7836334d86de06ff6f7e1a0558068ce6c04e34da81454791f477063e01;
the unchanged Image.gz SHA-256 is
223babc65100d79af3423713a24eb5657651b5a3013c77fc56fadd7c9772c759
and its MD5 is f905010abd38acb285df265ed59b6411.
The 1.24 payload is the installed-1.23-equivalent K3 baseline with only the
validated s5k3m5 module replaced (compressed SHA-256
8d7334a2914ee73a56038c83dbbfeab46d474e1a09450a9f9e3fc3c6df88b396,
uncompressed SHA-256
67aaa0320cbfa70a946a5e9bc8c94eb14996b25a643a5d60c540779c330e4c23).
This ABI-compatible module-only update does not flash the boot partition.
Earlier v24/R9/f1r2 pins remain historical evidence, not substitutes for
these active pins. This proves payload identity only, not hardware
qualification.

The intended `device.toml` tag `luma-kernel-7.2.15-luma1` is **BLOCKED**: no
matching upstream release tag exists, and the schema has no `commit` field.
Validator success does not prove tag existence. Family-branch adoption, PR
merge, a real release tag, and an atomic manifest/recipe/docs update remain
external requirements. The live SimplyLuma/linux PR #12 head observed
2026-12-24 (`de8a43a0f14dd841f3d0190df5801f67817e1e0a`) is open and moving;
it is not adopted and not a new pin.

The supplied tree must contain the native-rebuild payload and exactly 806
modules. The complete payload allowlist is 820 files: those modules plus 14
named modules.* indexes; every other file is rejected before and after
rpmbuild. Every module hash is verified before and after rpmbuild,
including s5k3m5, fastrpc, goodix_fp_tee, tfa9874, q6asm and
q6voice-common. The full text manifest is
packaging/rpm/kernel-modules-luma-reatoll-1.24.modules.sha256. The camera
module keeps the phone-verified s5k3m5 name (the flashed donor DTB binds
samsung,s5k3m5); the never-deployed s5k3m5sx rename is reverted. EROFS is
unset in the donor config, so no erofs module exists or is pinned. This is
payload verification, not a fresh compile during packaging; cross-host
binary reproducibility is not claimed. A hardware gate is still required
before claiming functional parity. The generated SRPM embeds the module
archive and is local-only, not a publication candidate.

The offline fingerprint recipes remain scripts/packages/build-libfprint-reatoll.sh
and scripts/packages/build-fprintd-reatoll.sh, with LIBFPRINT_SOURCE_ARCHIVE or
FPRINTD_SOURCE_ARCHIVE pointing to the approved official archives. Firmware and
other external inputs require origin, license/redistribution review and SHA-256
verification at build time. Proprietary firmware and the pinned original pmOS
donor are external inputs, not source-built files and not committed binaries.
The registered cleaner produces the reviewed cleaned ramdisk at build time.

Repository metadata must be reproducible from the frozen package set. Verify
repomd.xml and its detached signature with the recorded public key, for example
`gpgv --keyring <approved-public-keyring> repomd.xml.asc repomd.xml`, then test
install/remove/update/rollback in a disposable environment. Signing keys stay
outside source; provenance records only public fingerprints. Publication of the
repository or images requires separate approval.

All package builders record PHONE_ACCESSED=false, PACKAGE_INSTALLED=false and
HARDWARE_GATE_PASSED=false at build time. Deployment evidence is appended
separately and never backdated into a build manifest. Hardware-gate fields
remain false until the exact deployed hashes pass.

## Firmware

The device kit carries only reviewed, hash-pinned external firmware inputs whose
redistribution is approved. Wi-Fi and Bluetooth come from the base image
linux-firmware. Modem, ADSP, CDSP, video, display, touch, fingerprint and
keymaster material that remains in the phone firmware store is listed by name
and SHA-256 in firmware.manifest; no firmware binary or identity data is
committed. The Adreno 618 GMU/SQE and Novatek touch inputs are verified when
their RPMs are built. An unresolved external-input redistribution check blocks
the fully publishable-kit gate.

## Hardware acceptance and evidence

The complete item-level matrix is in the [R13+R7 Beta record](../../../docs/mobile/reatoll-r13r7-beta1.md). Every row remains PENDING
until it passes on the exact deployed hashes: repeated standalone boot, SELinux
enforcing, display/touch and four-rotation cutout behavior, all six cameras and
actuators, audio/UCM/haptics, D2 FastRPC, fingerprint, modem registration/data,
GNSS/sensors, suspend/power/charging/soak, Wi-Fi, Bluetooth, Waydroid/input,
USB serial early/post-boot/second-reboot control and NCM coexistence, and
install/remove/update/rollback including a fresh install.

Static similarity, compilation, the reported Nura cutout test and a successful
image unpack do not prove target-Realme parity. Record every failed or unrun
gate in the external provenance bundle. Beta distribution additionally needs
maintainer and BU64253 rights review and separate approval for every push, PR
edit, package-repository publication and image publication. Final 1.0 requires
a new plan and an explicit DBG-USB-SERIAL-01 removal or retention decision.
