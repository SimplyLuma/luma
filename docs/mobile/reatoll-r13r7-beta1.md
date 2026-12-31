# Reatoll R13 + R7 Beta 1.0 kit and all-work parity record

<!-- SPDX-License-Identifier: Apache-2.0 -->

Status: f1r2 kernel/module static evidence and the clean packaging rehearsal
passed under Davide's approved GNU-build-ID-only exception. The builds are
repeatably buildable; the loaded Images are identical except the 20-byte GNU
build-ID descriptor, and byte reproducibility is false. The official debug
image, repository lifecycle, deployment and hardware acceptance remain
pending. This is not a complete Beta static, deployment or hardware pass.
The provisional artifact label is r13r7-beta1.
Final kernel, boot-image, module-package and kit versions are assigned only
after the functional source head is fixed. Evidence is stored externally at
simplyluma/artifacts/r13r7-beta1/ on the build host; generated binaries,
archives, keys and identity data are not committed.

## Authority and non-overwrite boundary

Davide's 2026-12-20 instruction above the original plan authorizes source
changes, clean builds, and readback-first phone backup/flash/deployment and
hardware verification only after the plan's static gates and exact
artifact/hash/target-state approval are complete. Mirroring boot and bootbak
does not waive those gates or preserve a last-known-good partition. Public
pushes, PR edits, package/image publication, real calls/SMS and audible
listening tests remain separate explicit actions.
Never overwrite R7, R9, R13, boot-860-120, boot-860-120-serial or rollback
artifacts. Keep Image and modules matched, mask the updater during deployment,
preserve modem/identity/calibration partitions and dtbobak, and use fastboot
reboot rather than fastboot boot or continue. Davide decided on 2026-12-20
that boot and bootbak both receive the same matched image after readback; the
external readback and previous ostree deployment are the rollback pair. Change
one cause per reboot.

Linux head: 69d1492865c5b594f9cf0580d3f4c0caad771fa8, tree:
b833ae0fca1c51971e3ec1c56cff10151e211304. Its parent, former head
5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c / tree
8c9d31ba526734457f5599b71ad607b564e4b3bc, is superseded by the one-line
q6afe format fix recorded below. Luma base:
5ca3a46eff7eeae4f29e9d1588503aa719b18556. Fragment SHA-256:
d9ff314616adf1b73624041a2874c803ae203b8c0ff5daed25a968eb5882462c.
Resolved config raw/normalized SHA-256:
690345b1d50633454660151347762d8cb22aa842b863cbad22ed12e142d83817 /
60a4f7f00574408bfe275ddfea087bcb679714e023a3e0ee8e16f500edd032c4.
The functional reference is boot-860-120 plus reatoll1.20 modules, never a
source or binary donor. Its display confirmation was still pending at planning
time, so rollback is not called known-good until the actual readback and
display check pass.

## Merge and debug records

The kernel decision matrix, D1/D2, K1-K6/R9 retention, SELinux correction and
configfs-versus-legacy-g_serial coexistence rationale are recorded in Linux
luma/reatoll/7.2.15-luma1/R13R7-BETA1.md. D2 coordinates this repository's
hexagonrpcd-adsp-rootpd and hexagonrpcd-ssc services back to
/dev/fastrpc-adsp; SDSP remains /dev/fastrpc-sdsp and the fastrpc-* udev
wildcard remains reviewed. Every DBG-USB-SERIAL-01 source, payload, link, host
command and removal entry is registered in [DBG-USB-SERIAL-01](reatoll-debug-usb-serial-01.md).

The cutout values remain DSI-1, 1080x2400, top-left 253x108 pill and 93x93
corners. Davide's 2026-12-20 Nura test report supersedes UNCALIBRATED for
source-freeze approval. It is not target-Realme qualification; all four
rotations remain a Beta-blocking hardware gate and any value change needs new
approval.

## Donor ramdisk cleaning record (2026-12-20)

Davide approved one narrow donor-content exception: remove only the dormant
nested r.cpio from the pinned pmOS ramdisk, repack it, update the hash pins and
preserve the original as evidence. No parity exception is approved here; this
cleaning decision is the only approved donor-content exception and is not a
hardware, source-parity or deployment waiver.

Original identity: boot SHA-256
57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a,
compressed ramdisk 46946c93447b0a8b01765d27d2e7232421c4a95d79f2b5892c350d095a83f763,
and uncompressed cpio 70024c36676a1cf5725c6dc3df5560ebac11e8768e1c02ee488a70055f178078.
The removed r.cpio payload was a79faa1793340308a4b7c8d6bea800ca7f83675148b1aa93c12b0c4e478aef72.
It contained a DBG-AGENT loop that downloaded http://172.16.42.2:8000/R into
/tmp/cmd and sourced it. The active outer /init and /init_2nd.sh do not execute
that nested archive, but the original donor is retained only as evidence and is
never a flash candidate.

scripts/mobile/clean-reatoll-donor-ramdisk.py (SHA-256
15a97f65d0541e2f610c3d74913884097229934c2f6e00b1954e5a0554bf1f1b) copies retained
newc entries raw, never extracts paths, requires the exact input and removed
payload hashes, and refuses existing output. The cleaned cpio is
05718d003b705d9f39be967800c64076839026e3ac230bbcfb636bb0ac36f7f8 (29,243,904
bytes, 350 retained entries); the zstd -19 -T1 --no-check ramdisk is
19d980e7adcbbe4dbb3481b10e7e56ce5dc8f0645c4709c5a9618beedc61aa47 (10,323,906
bytes). Independent comparison proved every retained entry byte-identical and
exactly one entry removed. A second cleaning/compression run was byte-identical,
wrong-input rejection and the cleaned marker scan passed. Evidence directories
are donor-check-20261220T1610Z.L5qprG and donor-clean-20261220T.B7ZU3S outside
git. Two non-debug builder diagnostics using the donor kernel/DTB were also
byte-identical at 04e45b9f522361d82f51615a3a78b42fe03f0377e1e16557616d0cfe26c79ca0;
they are marked BUILDER_DIAGNOSTIC_ONLY=true and FLASH_CANDIDATE=false and are
not Beta outputs.

The functional reference remains boot-860-120 plus reatoll1.20 modules. The
pinned pmOS image supplies only the cleaned initramfs, never the Beta kernel,
DTB, modules or hardware-acceptance evidence.

## Consolidation and completed static evidence (2026-12-20)

Release 1.0 is absorbed into this Beta 1.0 integration line; it is not a
separate release track. Both former Release 1.0 tips were already ancestors of
the Beta heads. At 2026-12-20T21:11:12Z the clean main worktrees were detached
at their existing commits and only the merged local integration/release-1.0
refs were deleted. Beta heads/trees and all remote refs were verified unchanged;
no push or remote deletion occurred in that local step. Evidence is
branch-consolidation-20261220T211112Z in the external artifact directory. The
old .steer/plans/release-1.0-status.md is historical, not current build or flash
authority.

Davide subsequently approved deletion of all four remote release-1.0 branches
(linux and luma on GitHub and GitLab) on 2026-12-20. Every tip was re-verified
as the reviewed commit and a Beta ancestor, and each deletion used an
expected-tip lease. All four read back absent at 2026-12-20T21:21:51Z through
21:21:52Z; Linux GitHub also read back absent independently from a second build host. No
origin/upstream ref was touched, and no local or remote-tracking release-1.0
ref remains. Evidence is remote-release-branch-deletion-per-branch-20261220T211648Z.

Davide selected origin/main as the ADR-056 comparison base. For Luma this is
be1ea3044bd6a766374eb8da3303d1a8b9bbf0b1; release resolution must use that
explicit base on a disposable clean committed copy, not an implicit fetch or
the dirty worktree.

Independent r6/r7 config resolution produced byte-identical configs with raw
SHA-256 690345b1d50633454660151347762d8cb22aa842b863cbad22ed12e142d83817 and
normalized SHA-256 60a4f7f00574408bfe275ddfea087bcb679714e023a3e0ee8e16f500edd032c4.
Required-state and parity-fragment checks passed. Evidence is on the build host at
luma-kbuild/r13r7-beta1-config-20261220/ (external, not committed)
config-resolution-r7-verification.env and preflight-evidence-verified.env.
At that checkpoint the focused Luma suite passed 40/40 tests after the D2 payload additions; later checkpoints are recorded below.

Repository functional r4 exited zero: independent repository builds matched
except detached signatures; detached-signature verification, tamper rejection,
unsigned-RPM rejection, and disposable dnf5 install/update/downgrade/remove
passed. RPM_OSTREE_DEPLOYMENT_ROLLBACK_TESTED=false and the phone was untouched.
Evidence is build-host:luma-kbuild/r13r7-beta1-config-20261220/ (external, not committed)
repository-functional-r4.log and .rc. These results do not pass the pending
clean Beta build, real module verification, hardware, deployment or flash gates.

## Format-warning fix and clean-build restart (2026-12-20)

Davide selected “Fix it; restart clean builds” for the inherited q6afe memtest
format warning. The old r2 watcher was terminated at 22:02:44Z before r2
completed. Old r1 at 5d960993b57a completed and its independent 806-module
verification passed, but both are historical evidence for the superseded head,
not acceptance evidence for the current head.

Local signed-off Linux commit 69d1492865c5b594f9cf0580d3f4c0caad771fa8
(q6afe: fix reatoll memtest handle format), tree
b833ae0fca1c51971e3ec1c56cff10151e211304, changes only
sound/soc/qcom/qdsp6/q6afe.c: the u32 afe_cal_map_handle is printed with %x
instead of %llx. No cast and no runtime logic change were introduced. Linux
Beta tests passed 9/9. No push occurred. Evidence is
external format-warning-fix-20261220T220311Z/.

The focused Luma suite passed 46/46 after the debug and Beta input-pin
additions, before this format-fix decision. Its artifact-specific expectations
originally described the superseded 5d960993b57a outputs. They have now been
rebound only to the reviewed f1r2 evidence recorded below. Any pin from the
superseded head remains invalid unless independently re-verified; the current
selected artifact and manifest pins are listed below. The resolved-config pins
were re-verified on f1r1/f1r2.

The deterministic Git archive recipe reproduced the old uncompressed archive
exactly. The new 69d149286 uncompressed tar is 1,694,095,360 bytes with SHA-256
461d07b3b64543dd1be2037ad79bb13da6acb860e39388d648e82ab37eb03879; its archived
q6afe.c matches the worktree and its archive diff contains only that file.
Isolated preflight/f1r1/f1r2 scripts are prepared under new temporary prefixes.
They will start only after the compressed archive and its readback are verified;
no new build result is claimed here.

At the 22:18 UTC checkpoint, the pre-launch audit had corrected the second run
ID to f1r2, removed the host launcher's unsupported independent-verification
claim, and added two mandatory gates: the real external module verifier and a
hash-bound manual warning/module-path review. The audited host, watcher and
external-verifier wrapper SHA-256 values are
871ab783e5c04ed002515111dba8079b302fc3ee1332e5131efa48d51276b162,
87c340d93ff52b75d239ca9925020143bfabae7300eba9f08829b1a851e7c28b and
afb3ddc9f22639b6a8d54115f952a1459624357478ddcf42636ff6da583a39a1.
Any recurrence of the q6afe format warning blocks f1r2.

The derived comparator SHA-256
a8405dfaa5d69921d9aa2e6b77b9b010a4dc9e0c3d160953dc6e4a3fc0861082 reads the
DTB identity from the new preflight, requires f1r1/f1r2 key reuse and validates
the external and manual evidence files. Its four disposable positive/tamper
tests passed. The hash-driven rebind tool SHA-256
ba10174b1a601057d3295e8ae2e017ba618cfbb8e5005877c450fc7ac08ff9b1 also passed
a disposable synthetic rehearsal: all 46 focused tests passed and the canonical
worktree remained byte-unchanged. These are automation tests, not real Beta
verification. Evidence is in the external launcher-audit and
rebind-rehearsal-vc2rowx9 directories. The actual focused Luma suite also
remained 46/46 after the format-fix documentation edits, with artifact pins
still awaiting verified rebind at that pre-build checkpoint. New archive
compression was still running and no preflight or full build had been launched
at this checkpoint. The final real results and canonical rebind are recorded
in the next section; those earlier statements are not current status.

## f1r2 build-ID exception and canonical rebind (2026-12-21)

This section supersedes the earlier pre-build checkpoints above. f1r1 and f1r2
both completed from Linux head 69d1492865c5b594f9cf0580d3f4c0caad771fa8 and
tree b833ae0fca1c51971e3ec1c56cff10151e211304. f1r2 finished with launcher and
build exits 0 at 2026-12-21T11:32:17Z. Independent verification passed all 806
modules at 13:36:21Z; manual review passed at 13:39:02Z with 28 reviewed
warning lines, no q6afe format-warning recurrence, and an empty complete R9
module-path diff. The original comparator rejected the different Image.gz hash;
its failure record and log are preserved. Davide then explicitly approved
“Use f1r2 with exception” at 13:50:48Z, scoped only to GNU_BUILD_ID_ONLY. The
separate real exception comparator passed every other gate. Two successful
builds are not reproducibility evidence.

Root cause is confirmed as PYTHONHASHSEED_UNPINNED_A6XX_GENERATOR_SET_ORDER:
the launcher did not pin PYTHONHASHSEED and gen_header.py iterated a Python set,
changing A7XX/A8XX generated-template emission order. Seeds 3 and 42 reproduce
f1r1's header, seed 6 reproduces f1r2's, and control seed 1 differs. The
per-variant RESOLVE_REGS/COMPUTE_REGS blocks and header skeleton are
byte-identical; only emission order changed. The complete header diff has five
hunks/120 lines. vmlinux also has three 16-byte .debug_line differences tied to
generated a6xx.xml.h MD5 values; these are recorded, not hidden.

Both loaded Images are 40,036,360 bytes and differ in exactly 20 contiguous
bytes at zero-based offset 27,850,356, confirmed as the GNU build-ID
descriptor. Every other loaded byte is identical. f1r1 build ID is
372f07e692f84fe5638a98531e4a4bfd26568cb1; f1r2 is
845f8c237e72e9cf8a16ac81c9078cf9347152d0. Normalized loaded-Image SHA-256 is
7a56bfab4532af5cf290b83c59527c009a99e60ef3dd7b8c627a8a874ac3db09.
The accurate status is: repeatably buildable; loaded content identical except
GNU build ID; byte reproducibility false.

Selected f1r2 pins: Image.gz SHA-256
3ec1d4ad19b13e5763b13df14cb053e19e031b44a5176759b6883b8ee25bb317
(15,795,335 bytes), DTB SHA-256
e2e41e7e323fc5347500a9f2f45752952c238692ddc7488dc2b77de8498a7779,
and 806-row module manifest SHA-256
9f98d3b0f52034854701d2c7aabecaa93a38492942d6a19b76db0050cbe796e0.
f1r1 Image.gz d65726d03124d26e86d0c3c85ba116fe92100d55c8840a2fa383796aa3365b0d
(15,795,336 bytes) is comparison evidence only, not the selected artifact.
The matching g_serial.ko.zst manifest row is
1294abdec7b2ba2d284f586ebc574e7293736d91f412a4366d313753341f2de1.
Raw/normalized config, DTB, source archive, signing key and certificate pins
remain those recorded above and in the external evidence.

The canonical rebind ran once at preflight 2026-12-21T13:55:33Z with rc 0;
backup is rebind-build-id-exception-9nic14r6 in the external exception
directory. Postflight at 13:55:39Z verified only intended target files changed,
all 24 intentional status rows were preserved, the non-target tree was
unchanged, target readbacks were exact, and both module manifests were
identical. Current target SHA-256 values are:
- scripts/packages/build-kernel-modules-luma-reatoll.sh:
  440d3641e4a1c7375318928625c4d1f91cea6ed54b39610a2f045223121c22db
- packaging/rpm/kernel-modules-luma-reatoll.spec:
  4b65da148891b28f23107b11f3e50540eeb553ef5ef6dbb73db2df5e3144fd93
- packaging/rpm/kernel-modules-luma-reatoll-r13r7-beta1.modules.sha256:
  9f98d3b0f52034854701d2c7aabecaa93a38492942d6a19b76db0050cbe796e0
- scripts/mobile/build-reatoll-boot-image.sh:
  053c6fa1bf49a49733211bd413deed4bedbe18c4b520fab643ef209194e74fca
- devices/realme/reatoll/tests/test_realme_reatoll.py:
  b5def06b6335d43f2260ba547cfafcd826bb0a398779d1feda7da5cf45a92101
- devices/realme/reatoll/tests/test_realme_reatoll_r13r7_beta1.py:
  bfe8f70faae8f3d720e23b694d082bf4815958582afb034fa9197b49dd1743c6

Post-rebind, pre-documentation validation passed Bash/Python syntax, git diff
--check, 46/46 focused tests, and full check-devices (148 tests, one skip,
five valid devices). The initial source scan correctly remains preserved with
rc 2 because its unmasked identity regex flagged hexadecimal hash substrings;
the refined digest-masking scan passed with 27 text files, 3,464 added lines,
zero binary/archive payloads, zero sensitive-data findings and zero trailing
whitespace lines. No phone was accessed, no package was installed, and no
hardware gate passed.

This exception is not a parity exception and does not expand the only approved
donor-content exception above. The documentation-update rerun passed 46/46
focused tests and full check-devices (148 tests, one skip, five valid devices),
plus syntax, diff and refined source-scan checks. The clean packaging rehearsal
is recorded in the next section. Still pending: the official
r13r7-beta1-debug.img build and independent verification with --debug --g-serial,
reviewed cleaned donor ramdisk, reproducible repository metadata/signatures and
full provenance, disposable install/remove/update/rollback tests, every
hardware row, and exact artifact/hash/target-state deployment approval. Local
signed-off Luma commits require the final documentation, test and frozen-export
checks recorded externally; no commit or push is implied here.
FLASH_CANDIDATE=false, HARDWARE_GATE_PASSED=false, PHONE_ACCESSED=false and
PUSHED=false remain in effect.

## Clean-export packaging rehearsal (2026-12-21)

The independent packaging rehearsal used Linux head
69d1492865c5b594f9cf0580d3f4c0caad771fa8 / tree
b833ae0fca1c51971e3ec1c56cff10151e211304 and Luma temporary head
c3b613876560102614f99456c92e849e4c5d6497 / tree
5ea61b91f2f2d6ad6931c8599ef827f25a049a35. All 27 intended Luma files matched
the canonical content and mode at that checkpoint. This was a packaging
rehearsal, not a final signed source freeze; final documentation and export
identity are recorded externally in STATE.md.

The first debug RPM build failed because Fedora BRP rewrote #!/bin/sh to
#!/usr/bin/sh and broke the builder's source/payload byte comparison. The
failed output is preserved. The canonical debug spec then added only the
narrow %global __brp_mangle_shebangs_exclude ^/bin/sh$ exclusion, with its
reason documented; its SHA-256 is
57649ea530a09326c87c2418061799e81fb98aeeb393918ebd0185131ceb4d60. The second
clean build passed. Debug helper source and RPM payload both hash to
3c21657c58502a29e293a2e1b4c4d6aba0db349b868b8b01c3c2ce66b7f6eb1a. The debug
RPM is cafe84253c9fce4926cb1bbd2ee26e8217cb9add497218f50a8ff598bfc8c2bb
(10,425 bytes), its SRPM is
06bf00e1e06583839a3661428781e609df59230716e05dcd0fc82d16e1c77b28 (16,543
bytes), and its source tar is
40ebb8754cb42f26a745125e2ae912a0164f021e461690b46d60c9d0be7ea27e.

The platform RPM is
a27a5510ed250c71f994dc3ad01a8ae66440114101aa5ffaec44343efbad6772 (239,421
bytes), its SRPM is
6149065035cf3c5b25104ed8aa9885236a88d21f1cdc3cfa3100280c9affe835 (243,681
bytes), its spec is
669109b815b42632cd5ef6c161b85f08ba81418f957ed6d205519ffe1d58c503, and its
geometry input is e3ea07fd08d340edd6402a470ba9aa4de1c64b004554524e1f7247147caf4481.
The corrected manual review recorded UNEXPLAINED_WARNINGS=0; the earlier
incomplete diff is preserved and is not proof.

The module packager reproduced raw config
690345b1d50633454660151347762d8cb22aa842b863cbad22ed12e142d83817 and
normalized config 60a4f7f00574408bfe275ddfea087bcb679714e023a3e0ee8e16f500edd032c4.
It verified exactly 806 modules and 820 allowed payload files. The module RPM
is 3b1c7c9d46cd2295cca906dac27705f75879fdd1129abff1825fc7e69743bc0b
(183,369,280 bytes), its SRPM is
b6c742d9c662cb159b7e25dfadcc88ec827d9b7a89934d5cf67ad94e6b37c50e
(188,224,286 bytes), its source tar is
decf452bac8402bb759a047091b62a975ea51402912f203597d4810aeeedfcc7, and its
spec is 4b65da148891b28f23107b11f3e50540eeb553ef5ef6dbb73db2df5e3144fd93.
Independent RPM and SRPM regular-file inventories both matched f1r2 with zero
diff lines, with no extra files, symlinks or boot artifacts. The g_serial pin
remains 1294abdec7b2ba2d284f586ebc574e7293736d91f412a4366d313753341f2de1.
All six RPM/SRPM files and their SHA256SUMS read back on the build host. Evidence is in
packaging-rehearsal-precommit/ below the external exception directory.

These are exact locally verified packages, not published or installed
artifacts. RPM byte identity and cross-host binary reproducibility are not
claimed. The official debug image, final repository metadata/signatures,
disposable lifecycle tests, deployment and every hardware row remain separate
gates. PHONE_ACCESSED=false, PACKAGE_INSTALLED=false and PUSHED=false.

## All-work functional parity inventory

Every row maps dirty-image/R7/R13/K1-K6/D2/R9/debug/packaging work to
reviewable source and an acceptance test. PENDING means exactly that; no row
is inferred passed from source similarity or compilation. Any missing source
or test equivalence blocks Beta 1.0 unless Davide explicitly approves a
documented exception. No parity exception is approved here. The only approved
donor-content exception is the narrow r.cpio cleaning recorded above.

| Area | Publishable-source mapping | Static acceptance | Target hardware acceptance |
| --- | --- | --- | --- |
| Display cutout and safe area | config/mobile/display-geometry/realme-reatoll.json and README.md; packaging/rpm/luma-reatoll-platform.spec; scripts/mobile/build-reatoll-platform.sh | devices/realme/reatoll/tests/test_realme_reatoll.py checks exact rectangles, provenance and RPM payload identity | PENDING: pill/corners, no clipping or camera overlap, safe areas in all four rotations |
| Cameras and actuator | Linux sm7125-realme-reatoll.dts; s5k3m5sx.c, gc2375h.c, bu64253.c and K1-K6; src/luma-reatoll-platform/root/usr/sbin/luma-camera-bringup.sh and luma-camera-bringup.service; libcamera IPA files in the platform tree | Linux tests/test-r13r7-beta1.py checks six compatibles and rotations including gc8054=270 and imx471=90; existing camera-bringup test; normalized reference comparison in the external bundle | PENDING: preview/capture with all six, orientation, focus and actuator tests; classify every residual DTB/driver delta |
| Display and touch | Current MDSS/framebuffer handoff, NT36672C panel/touch DTS and drivers; Beta config fragments | DTB build/schema/structural comparison and config review | PENDING: 1080x2400 fresh-boot display, touch, brightness and suspend/resume display |
| Audio, UCM and haptics | src/luma-reatoll-platform/root/usr/share/alsa/ucm2/Realme/reatoll/, luma-call-audio.sh, q6voiced sources, luma-audio-amp.service, feedbackd realme,reatoll.json; Linux VA-DMIC=2400000 | Platform spec payload checks and existing unit/script tests | PENDING: playback, capture and routing plus haptics; audible listening needs separate explicit approval with Davide present |
| ADSP/CDSP FastRPC D2 | Linux sc7180.dtsi properties; Luma hexagonrpcd-adsp-rootpd drop-in, hexagonrpcd-ssc.service, unchanged SDSP drop-in and 10-fastrpc.rules | test_realme_reatoll.py D2 test plus Linux D2 test; no secure-ADSP dependency in the platform services | PENDING: /dev/fastrpc-adsp and /dev/fastrpc-cdsp, active root-PD/SSC, sensors/audio/CDSP and unchanged SDSP |
| Fingerprint | Linux goodix_fp_tee driver and K1-K6 where applicable; platform reatoll-fingerprint.conf, fprintd drop-ins, fprintd-heal units and tmpfiles; packaging/rpm/luma-reatoll-firmware.spec and pinned hash-verified inputs | Existing fingerprint source/recipe tests and complete payload/firmware hash review | PENDING: enrollment/authentication or the approved done-criteria test on exact Beta hashes |
| Modem and data | Linux config; luma-modem-bringup.sh/.service, luma-qrtr-smd.service, rmtfs/tqftpserv/ModemManager platform units, luma-mobile-profile and devices/realme/reatoll/firmware.manifest | Source-only/identity-data/autoconnecting-profile scans and platform tests | PENDING: registration and data; real calls/SMS require separate explicit approval, local SIM and owner's number only |
| GNSS and sensors | platform gnss/gnssmon.c, qraw.c, nmea-sock.c, luma-gps.sh, qcom-gps.service, geoclue 91-luma-gps.conf, hexagonrpcd-ssc.service, 81-ssc-reatoll-sensors.rules and iio-sensor-proxy drop-ins | Platform build and service/script tests | PENDING: GNSS fix and accelerometer/gyro/proximity/light tests as applicable |
| Suspend, power and charging | Current kernel K1-K6/UFS/ADSP fixes and Beta config; rproc-adsp-recovery-off.service and existing normal runtime/reboot watchdog configuration, which is not debug-owned | Config-drift review and targeted retained-fix tests | PENDING: repeated suspend/resume, soak, charging/battery and thermal checks |
| Waydroid and input | src/luma-android/bin/luma-waydroid-container, luma-waydroid-session, luma-android service/data and luma_android engine; src/luma-reatoll-platform/root/usr/sbin/luma-mobile-profile; config/mobile/systemd-preset/80-luma-handheld.preset | Existing luma-android unit tests and mobile-profile payload checks | PENDING: Waydroid launch and touch/input regression |
| K1-K6, D2 and R9 | Linux 73f52681158f, new coordinated D2 commits, 1ad0531486dd through 69d1492865c5; Luma D2 commit on top of b31c3488b without rewriting it | Independent diff/patch-series reproduction and Linux/Luma targeted tests | PENDING: item-by-item same-or-better result against boot-860-120 plus reatoll1.20 |
| USB serial debug | Linux config and matching g_serial.ko.zst; official builder; src/luma-reatoll-debug helper/hook/units; luma-reatoll-debug.spec and builder; [DBG-USB-SERIAL-01](reatoll-debug-usb-serial-01.md) | test_realme_reatoll_r13r7_beta1.py, mocked configfs helper success/rollback/refusal tests, donor-cleaner/builder pin tests, image unpack/readback, registered-payload and negative-residue checks | PENDING: early ping/response, post-boot and second-reboot read/write root shell, NCM/SSH coexistence, no UDC steal/ACM loss/UFS stall/witness regression |
| Packaging, update and rollback | devices/realme/reatoll/device.toml, boot.toml, firmware.manifest, INSTALL.md and tests; socs/qcom/sm7125/soc.toml; module/firmware/platform/debug recipes and scripts | Clean RPM/SRPM payload comparison, check-devices wrapper, repository metadata and detached-signature verification | PENDING: disposable install/remove/update/rollback, fresh install without hand-applied fixes, then phone update/rollback |
| Image, DTB, modules and boot image | Frozen Linux/Luma exports; guarded BUILD.md sequence; scripts/mobile/build-reatoll-boot-image.sh --debug --g-serial; external provenance bundle | Two clean independent builds, independent config/ABI/manifest/schema/warning/hash/component checks and distinct r13r7-beta1-debug.img | PENDING: repeated standalone boot on exact deployed hashes |

## Acceptance and evidence rules

Static rows gate deployment only after independent verification. Hardware rows
run on the exact deployed hashes under the deployment authorization, but real
calls/SMS and audible listening still need their own approval. Beta
distribution additionally needs maintainer and BU64253 rights review plus
separate approval for every push, PR edit, package-repo publication and image
publication. Realme/linux-phone material goes only to the approved vm-fedora
/mnt/shared/linux-phone mirrors with verified readback, never Nextcloud.

The final acceptance record must link source heads/trees, logical patches and
clean exports, raw/normalized configs, toolchains, external-input licenses and
hashes, complete logs, artifact/RPM/repository hashes, debug register, every
review and every unrun or failed gate. Final 1.0 remains consolidated in
this plan; no separate Release 1.0 plan or integration branch is to be
created. It still requires an explicit DBG-USB-SERIAL-01 removal or retention
decision and every gate in this plan.
