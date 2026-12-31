<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Building the Realme 6 Pro (reatoll) boot image and kernel

## Overview

The reatoll boot image and module payload use **different source and payload
pins that are not interchangeable**:

| Input | Source | Pin/status |
|-------|--------|------------|
| Current module-recipe source pin (manifest 1.22) | arielrossolato/linux branch `sm7125` | `5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c` (active pin in `build-kernel-modules-luma-reatoll.sh`; `FULL_KERNEL_RECOMPILE=false`) |
| Historical Beta 1/earlier recipe pin | arielrossolato/linux branch `sm7125` | `925382a3f081ebb04c33f85c766df577346c8b6f` (superseded; retained as historical evidence only) |
| Deployed 1.20 kernel payload | historical build tree | `7312d6fb603e6e0b9e4fde83a72f9923182cf26f` |
| Live PR #12 head observed 2026-12-24 | open PR against `luma-7.2` | `de8a43a0f14dd841f3d0190df5801f67817e1e0a` (moving; not adopted or repinned) |
| DTB (`sm7125-realme-reatoll.dtb`) | PR #12 source; recovered-lineage exception still requested | not a qualified deployed-DTB substitute |
| Ramdisk + header | pmOS donor boot image (kernel 7.3.3, cam8 lineage) | SHA-256 `57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a` |

The donor supplies only the initramfs ramdisk and the boot image header
fields (page size, offsets, OS version). The kernel, DTB, command line, and
a Luma-built ramdisk overlay are all produced from this repository and the
kernel source. The donor ramdisk's own kernel modules are never loaded —
every driver needed before root mounts is built into the Luma kernel.

## Kernel source

- **Fork/branch:** `arielrossolato/linux:sm7125`, open as SimplyLuma/linux
  PR #12 against base `luma-7.2`.
- **Current module-recipe `kernel_source_head`:** `5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c`
  (manifest `1.22`, `FULL_KERNEL_RECOMPILE=false`). This is the active pin in
  `build-kernel-modules-luma-reatoll.sh`; it is not the live PR head, not the
  deployed 1.20 head, and not the superseded earlier recipe pin.
- **Historical Beta 1/earlier recipe pin:** `925382a3f081ebb04c33f85c766df577346c8b6f`.
  Superseded by the current `5d960993…` pin; retained as historical evidence
  only. The R9 fragment-resolution flow tied to this lineage is retired.
- **Deployed 1.20 build head:** `7312d6fb603e6e0b9e4fde83a72f9923182cf26f`. The supplied deployed module
  payload and its captured full config belong to this historical build.
- **Live PR #12 head observed 2026-12-24:** `de8a43a0f14dd841f3d0190df5801f67817e1e0a`. The PR is open and
  moving; this observation is not a new recipe pin. H4 `net/qrtr/ns.c` and
  INT `qcom_glink_*` changes are staged separately, not yet committed.
- **Intended `device.toml` tag:** `luma-kernel-7.2.15-luma1`, explicitly
  **BLOCKED**. No matching SimplyLuma/linux release tag exists.

There is no `commit` field in `device.toml`; the schema rejects it. Validator
success checks the local tag string's shape, not upstream tag existence or
reproducibility. The external adoption path is: create/use the `sm7125`
family branch, retarget and merge PR #12, publish a real release tag, then
atomically update the manifest, recipe, and these documents. Do not repin to
the moving PR head independently.

## Kernel config

The kernel config is assembled from three family fragments in the kernel
source tree, merged in order over `defconfig`:

1. `luma/config/luma.fragment`    — SHA-256 `7ff75a86483cf2aa094b5c7757209fce7ba98da5771428b5c48379d914451a64`
2. `luma/config/sm7125.fragment`  — SHA-256 `f2f770baa341ea18297d54f8167a2acce1dc2d8e56e794d1822282b25721ac4c`
3. `luma/config/release.fragment` — SHA-256 `b06b682217d78f2b3a05a7842d352306616af29d2c3f0330becea5ef8d70a9ba`

For device parity with the deployed 1.20 kernel, a fourth overlay is merged
after `release.fragment`:

4. `luma/reatoll/7.2.15-luma1/sm7125-reatoll-parity.fragment` — SHA-256 `ce27299dd6e88b6ca422aec595b7028a7eae50433c61eea600600a9f096120e3`

The parity overlay resolves to config SHA-256
`484c4b114980f2186b4a554f18aff1384c4e0463b526e00bdbdb7ceb83ccffd3` on the
pinned toolchain (Clang/LLD 22.1.8). It differs from the captured deployed
config only by three explicit feature changes (`CONFIG_CFI`,
`CONFIG_DEBUG_INFO_BTF`, `CONFIG_MODULE_SIG` from `n` to `y`) and 24
reviewed Kconfig default/dependency additions.

The full per-device config captured from `/proc/config.gz` on the deployed
kernel (SHA-256 `0d32393376238f9850dab39f03d0b2c51b5d0c8d4d429b73aa599d28d8e810eb`)
is intentionally **not** committed. The family fragments alone do not
reproduce it.

## Build commands (from the kbroot chroot on <internal-host>)

The kernel build runs inside the Fedora 44 aarch64 chroot at
`<workspace>/luma-kbuild/kbroot/` on <internal-host>, launched via
`<workspace>/luma-kbuild/run-rootless-chroot.sh`.

The checkout below is the current `5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c`
module-recipe pin (manifest 1.22), not the live PR head, not the deployed 1.20
head, and not the superseded `925382a3…` earlier recipe pin. It must not be
presented as proof that the deployed payload was rebuilt.

```sh
# Inside the chroot, with the kernel source at /ksrc:
cd /ksrc
git checkout 5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c
test -z "$(git status --porcelain)"

# Resolve the config
make ARCH=arm64 LLVM=1 defconfig
scripts/kconfig/merge_config.sh -m .config \
  luma/config/luma.fragment \
  luma/config/sm7125.fragment \
  luma/config/release.fragment
scripts/kconfig/merge_config.sh -m .config \
  luma/reatoll/7.2.15-luma1/sm7125-reatoll-parity.fragment
make ARCH=arm64 LLVM=1 olddefconfig

# Verify the resolved config hash
test "$(sha256sum .config | cut -d' ' -f1)" = \
  484c4b114980f2186b4a554f18aff1384c4e0463b526e00bdbdb7ceb83ccffd3

# Generate the module-signing key (keep openssl OFF PATH during config)
# See the kernel source's luma/reatoll/7.2.15-luma1/BUILD.md for the
# exact gen_key_override incantation.

# Build
make -j6 ARCH=arm64 LLVM=1 LOCALVERSION=+ Image.gz modules
make -j6 ARCH=arm64 LLVM=1 LOCALVERSION=+ qcom/sm7125-realme-reatoll.dtb
make -j6 ARCH=arm64 LLVM=1 LOCALVERSION=+ \
  INSTALL_MOD_PATH=/tmp/reatoll-modules modules_install
```

The source path must be `/ksrc` for DWARF `DW_AT_comp_dir` reproducibility
when comparing module hashes against the historical 1.20 build.

## Boot image assembly

```sh
scripts/mobile/build-reatoll-boot-image.sh \
  --donor  <pmOS-donor-boot.img> \
  --kernel <Image.gz> \
  --dtb    <sm7125-realme-reatoll.dtb> \
  --output <luma-realme-reatoll-boot.img>
```

The script:
1. Verifies the donor's SHA-256 against the pinned value
2. Unpacks the donor, verifies the ramdisk SHA-256
3. Appends a Luma-built cpio overlay containing:
   - `/init_functions.sh` (leaves `/boot` on the root filesystem)
   - `/usr/lib/luma/ostree-boot.sh` (OSTree boot resolver)
   - `/hooks-extra/50-luma-ostree-default.sh` (default deployment hook)
   - `/usr/lib/ostree/ostree-prepare-root` (shared wrapper)
   - `/etc/luma-fp6-ostree` (OSTree marker file)
4. Rebuilds the boot image with the Luma kernel, DTB, and command line
5. Adds an unsigned AVB hash footer (algorithm NONE, sha256)
6. Verifies the result by unpacking and comparing

The donor boot image SHA-256 is pinned in the script:
`57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a`.
The donor ramdisk SHA-256 is:
`46946c93447b0a8b01765d27d2e7232421c4a95d79f2b5892c350d095a83f763`.

## Kernel modules package

```sh
OUTPUT_DIR=/tmp/reatoll-kmod-rpm \
  scripts/packages/build-kernel-modules-luma-reatoll.sh \
  --kernel /path/to/clean-linux-5d960993b57a \
  --tree /tmp/reatoll-modules
```

This script **does not recompile** the kernel or modules. It:
1. Verifies the kernel source HEAD matches the pinned commit
2. Verifies the config fragment SHA-256 hashes
3. Resolves a fresh config from the fragments (proving they resolve at the
   pinned head, not that they match the deployed config)
4. Verifies a **supplied** `modules_install` tree against the 806-module
   manifest (SHA-256 per module)
5. Packages the verified tree into an RPM

## What `FULL_KERNEL_RECOMPILE=false` means

The kernel-module build script writes `FULL_KERNEL_RECOMPILE=false` to its
`manifest.env`. This means:

- The script **verified and packaged** a pre-built `modules_install` tree
  that was supplied to it. It did **not** compile the kernel or any module
  from source.
- `DEPLOYED_CONFIG_REPRODUCED=false` — the resolved fragment config was
  not proven byte-identical to the config captured from the deployed
  kernel.
- `HARDWARE_GATE_PASSED=false` — no on-device hardware validation was
  performed.

**When to set `FULL_KERNEL_RECOMPILE=true`:**

Set it to `true` only after all of the following are true:

1. The kernel `Image.gz`, DTB, and all 806 modules are built from source
   using the exact commands in the kernel source's
   `luma/reatoll/7.2.15-luma1/BUILD.md`, from the pinned commit, on the
   pinned toolchain (Clang/LLD 22.1.8, Fedora 44 aarch64).
2. The resolved `.config` SHA-256 matches the parity target
   `484c4b114980f2186b4a554f18aff1384c4e0463b526e00bdbdb7ceb83ccffd3`.
3. The built module set matches the 806-module manifest (same paths; bytes
   may differ due to signing key and DWARF compilation directory).
4. A hardware gate on a real device validates boot, camera, fingerprint,
   audio, modem, WiFi, and display.

Until all four conditions hold, `FULL_KERNEL_RECOMPILE=false` is the
honest status. The current 1.20 modules were built from `7312d6fb603e6e0b9e4fde83a72f9923182cf26f` with a
captured full config that is not published. The active module recipe pins
`5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c` (manifest 1.22); the superseded
earlier recipe pin was `925382a3f081ebb04c33f85c766df577346c8b6f`; the live
PR head observed on 2026-12-24 was `de8a43a0f14dd841f3d0190df5801f67817e1e0a`.
No alternative head is silently substituted for the active recipe pin.

## Current reproducibility status

| Claim | Status |
|-------|--------|
| Current module-recipe source pin recorded | **Yes** — `5d960993b57a13756c7f9dbdaf7fcf2f4ed6ef6c` (manifest 1.22) in the build script, not device.toml |
| Historical earlier recipe pin distinguished | **Yes** — `925382a3f081ebb04c33f85c766df577346c8b6f`; superseded, historical evidence only |
| Deployed 1.20 head distinguished | **Yes** — `7312d6fb603e6e0b9e4fde83a72f9923182cf26f`; not the recipe pin |
| Live PR #12 head distinguished | **Yes** — `de8a43a0f14dd841f3d0190df5801f67817e1e0a` observed 2026-12-24; moving and not adopted |
| Upstream release tag exists | **No** — `luma-kernel-7.2.15-luma1` remains BLOCKED |
| Config fragments pinned by SHA-256 | **Yes** — in build script |
| Fragment config resolution proven | **Yes** — build script resolves fresh config |
| Deployed config reproduced from fragments | **No** — captured config not published |
| Kernel recompiled from source | **No** — `FULL_KERNEL_RECOMPILE=false` |
| Module payload verified against manifest | **Yes** — 806 modules, SHA-256 each |
| Boot image donor pinned | **Yes** — SHA-256 in build script |
| Boot image assembled by script | **Yes** — `build-reatoll-boot-image.sh` |
| Hardware gate passed | **No** — `HARDWARE_GATE_PASSED=false` |

## Beta 2 boot image re-base (2026-12-25)

Status: **flashed, activated and running on the phone since 2026-12-25**.
The boot readback is byte-identical and remote checks pass. The hardware gate
remains open for Davide-only tests; `luma-updated` remains masked.

### Root cause of the Beta 2 activation failure

The flashed v24 image (md5 `4aceb8d1fb691e550ef7834909663374`) carried a
ramdisk made of the pinned donor archive plus exactly one added file,
`root/.ssh/authorized_keys`. The documented OSTree overlay was missing. The
older working image used the same donor base segment (SHA-256
`70024c36676a1cf5725c6dc3df5560ebac11e8768e1c02ee488a70055f178078`) and did
append the overlay, whose `init_functions.sh`, `ostree-boot.sh`,
`ostree-prepare-root` and hook are byte-identical to this repository.

Because the v24 initramfs bind-mounted the old root directly instead of running
OSTree finalization and `ostree-prepare-root`, the staged rpm-ostree deployment
`45e7685c…` was never activated and its `/etc` was never merged.

### What changed

- New generator `scripts/mobile/derive-reatoll-beta2-boot-builder.py` derives
  `scripts/mobile/build-reatoll-beta2-boot-image.sh`, a separate Beta 2 variant
  with the proven-v24 pins hardcoded and every replacement asserted. The
  official builder and `boot.toml` are unchanged at HEAD: the reviewed tests
  require the fixed official pins, and they forbid `pstore.compress=none`
  (`CONFIG_PSTORE` is unset, no ramoops node), so the candidate intentionally
  drops that inert token and keeps everything else, including
  `ostree=/ostree/root.a` and `androidboot.slot_suffix=_a`.
- New tests: `devices/realme/reatoll/tests/test_realme_reatoll_beta2_boot_builder.py`
  (5 tests).

### Candidate and provenance

- Image: `build/beta2/boot-reatoll-v24-ostree.img` (on <internal-host>), 67108864
  bytes, SHA-256 `81cab69e6151b83ae0786eea80f2cb6155c718fadaf65c94632a4556946865ef`.
- Pins: kernel `514b8bab…`, DTB `9ef2fa19…`, header from the v24 readback
  `6406bb15…`, overlay `e7a9c324…`; full values in `build/beta2/boot-manifest.txt`
  and `build/beta2/inputs/SHA256SUMS`.
- The initramfs still starts from the pinned **binary** pmOS donor ramdisk plus
  the reviewable overlay. This is not a from-source initramfs. Both donor and
  corrected sources contain the standard pmOS rescue-telnetd block; the verified
  removals are the OSTree bypass/hacked init scripts and the injected
  `root/.ssh/authorized_keys`.

### Verification (all passed)

- Independent verifier: header/kernel/DTB match flashed v24; cmdline equals v24
  minus only `pstore.compress=none`; effective initramfs has 357 entries with
  the reviewed OSTree files and marker, no nested `r.cpio`, no injected SSH key,
  donor-original `init_2nd.sh`.
- Rebuild byte-identical; the generated variant reproduces the same hash.
- `tools/check-devices.py`: 303 tests OK, 2 skipped, 5 devices valid.
- reatoll unittest discovery: 201 tests OK, 1 skipped.

### Activation and flash result (2026-12-25)

The pre-flash concern was real: the staged deployment `45e7685c…` had no BLS
entry and an unmerged `/etc`. Activation proceeded only after Davide approved
the flash/reboot window.

- `ostree admin finalize-staged --sysroot=/sysroot` was a no-op because that
  override hid the staged deployment. Running `ostree admin finalize-staged`
  without the override succeeded and merged `/etc`: 32 modified, 1 removed,
  147 added. `fstab`, hostname, camera/QRTR/modprobe configuration and
  NetworkManager profiles were verified preserved.
- Finalization left Beta 2 marked rollback and the old deployment as default.
  `rpm-ostree rollback` without `-r` did not rewrite the hand-edited BLS
  entries. With Davide's explicit approval, only the `version` fields were
  swapped: phone `/boot/loader.0/entries/ostree-1.conf` 2 → 1 (`aeef92e0…`)
  and `ostree-2.conf` 1 → 2 (`45e7685c…`). Diffs confirmed no other lines
  changed. Backups: `/var/tmp/luma-beta2-pre-reorder/` and
  `/var/tmp/luma-beta2-pre-version-swap/`.
- The approved flash used `scripts/flash-phone.sh`, boot only, `-S 8M`; it
  exited 0 and rebooted. A direct-I/O readback from
  `/dev/disk/by-partlabel/boot` (`/dev/sde11`) returned 67108864 bytes with
  SHA-256 `81cab69e…` and `cmp` identical to the candidate. Saved as
  `build/beta2/boot-reatoll-v24-ostree.readback.img`.
- The phone booted
  `45e7685c4631b4a6dbcd81eaf50fc38ac9510b7f9334159513be8d4da8d6dd75.0`;
  resolver state is `index=0`, `entries=2`, `reason=default`. Verified:
  platform `0.7.1-11.luma.1`, modules `7.2.15-1.luma.reatoll1.22`, firmware
  `20261223-1.luma.sourcebuilt1`, kernel `7.2.15-luma1-reatoll+ #5`.
- Pre-flash payload checks held: staged modules 1.22 were byte-identical to
  the old bind-mounted set (820/820), and post-boot SSH works from the
  persistent `/var/roothome` key. The old module bind mount is gone.

### Post-boot verification and fstab fix

Remote checks found modem/CDSP/ADSP running, `rmtfs.service` and
`hexagonrpcd-ssc.service` active, the `Realme-reatoll` audio card, two IIO
devices with active `iio-sensor-proxy`, powered Bluetooth controller, DRM
card/render node, six input events including SPI touch, `/dev/goodix_fp` and
the flash LED. SSH, WiFi, NetworkManager profiles and the mobile
profile are present; WiFi ping to 1.1.1.1 passed 2/2.

All six registered libcamera IDs reached `PLAYING` and streamed real frames in
bounded five-second tests (134, 138, 139, 137, 131 and 268 frames
respectively). This proves frame streaming, not visual colour/quality.
Libcamera still logs the `s5k3m5` rectangle error and missing sensor-helper
properties. First-boot visual verification remained open at that time; the live camera pass on 2026-12-26 is recorded in the camera status update at the end of this document.

The first boot was `degraded` because the active `/etc/fstab` line
`/sysroot/boot /boot none bind 0 0` duplicated the `boot.mount` generated by
`ostree-system-generator`, making `systemd-fstab-generator` exit 1. The
corrected initramfs skips LumaBoot using its own `/etc/luma-fp6-ostree` marker;
it does not read the deployment fstab. The duplicate line was therefore
replaced with explanatory comments, keeping the file non-empty, followed by
`systemctl daemon-reload`. No reboot was needed. Result:
`systemctl is-system-running` = `running`, no failed units, and `/boot` remains
ext4 at `/dev/loop0p2[/boot]`. Backup:
`/var/tmp/luma-beta2-fstab-pre-fix/fstab.before` (SHA-256 `109fa1e7…`);
current fstab SHA-256 `c18afd96…`.

### Flash policy, rollback and remaining gate

Flash only through `scripts/flash-phone.sh` (boot-only, `-S 8M`, md5/readback
gate) with Davide's explicit approval. Never flash
dtbo/bootbak/modemst/dtbobak; never use `fastboot boot` or `continue`; one
cause per reboot; `luma-updated` stays masked through the hardware gate. Any
further reboot needs fresh approval.

The older `1f5f63b5…` deployment disappeared from the list after finalization.
Current rollback is the previous
`aeef92e0411a8a6ac71be4d92668d3f7a312512788f69c79717a87807dc701e4.0`
deployment plus the saved v24 readback
`build/beta2/inputs/header-v24-readback.img` (67108864 bytes, MD5
`4aceb8d1fb691e550ef7834909663374`, SHA-256
`6406bb15a29ca28e2330d0d1316d1806b4088f780521af4d3aec12831419b7de`).
Reflashing or rebooting for rollback requires separate approval.

Still requiring Davide: listening tests, real fingerprint enrollment and
verification, display/touch and cutout visual checks, SIM insertion and
call/SMS/mobile-data tests, Waydroid launch and visual checks, and suspend
testing. Both SIM slots are currently empty (`sim-missing`); Waydroid reports
`Session: STOPPED`, `Vendor type: MAINLINE`. `HARDWARE_GATE_PASSED=false`; no
push has been made.

## Second approved reboot: Beta 2 remains active; hardware gate still open

2026-12-25 15:05 CET. The second approved reboot was requested at 13:43:17Z and SSH returned at 13:44:08Z. Running deployment: `45e7685c4631b4a6dbcd81eaf50fc38ac9510b7f9334159513be8d4da8d6dd75.0`; rollback: `aeef92e0411a8a6ac71be4d92668d3f7a312512788f69c79717a87807dc701e4.0`. Boot readback SHA-256 remains `81cab69e6151b83ae0786eea80f2cb6155c718fadaf65c94632a4556946865ef` and is `cmp`-identical to the reviewed candidate. Root, `/boot` and `/sysroot` mounts are the intended ext4 OSTree paths; fstab SHA-256 is `c18afd96fdd9afcbece279398b821a336443469115d81d6515d10abab94f1623`. `luma-updated` remains masked and rpm-ostree is idle.

Current systemd state is `degraded`, with zero failed units and no jobs. The `luma-vitals-power-guard` ordering cycle, hexagon sysusers/restart warnings and soundwire mismatches are also present in the previous boot; they are not new Beta 2 regressions. No further reboot or unit change was made. Remote presence checks passed for audio nodes, two IIO devices with `iio-sensor-proxy` active, connected DSI display, SPI touch/input, fingerprint device node, flash LED and WiFi (2/2 ping). Waydroid remains STOPPED/MAINLINE.

The post-reboot libcamera recheck was blocked by the existing WirePlumber video-capture process and `prairie-camera` app holding `/dev/media0` and `/dev/video0`; libcamera reported busy links/no available cameras. Those consumers were left untouched. This was unresolved at the time of this 2026-12-25 snapshot, not a confirmed camera regression; the 2026-12-26 live verification below closes it. First-boot six-camera frame counts `134/138/139/137/131/268` remain first-boot evidence only. Evidence: `build/beta2/post-fstab-reboot-final.log`, `build/beta2/fstab-verification-reboot.log`, and `build/beta2/gst-camera-enum.log`.

Davide reports that the camera cutout looks great; this is user-reported positive visual feedback only. `HARDWARE_GATE_PASSED=false`: listening, real fingerprint, visual display/touch/cutout review, SIM/call/SMS/data, Waydroid visual and suspend still require Davide. No rollback and no push.

## Camera status update — 2026-12-26 (6/6 working and correctly oriented)

- **Status:** all **6/6 cameras are working and correctly oriented** on the live
  phone, verified inside the real `org.projectluma.Camera` Flatpak sandbox
  through the production camera-portal path on the K2 kernel
  (`7.2.15-luma1-reatoll+ #orch-20261226-k2`) with the `.05` stack live
  (`libfprint` reatoll9, `fprintd`/`fprintd-pam` reatoll1.7,
  `luma-reatoll-platform` 0.7.1-14); `systemctl is-system-running=running`,
  0 failed units.
- **Viewfinders:** all 6/6 portrait `720x1280`. `strip_image_orientation_tag()`
  in `camera_backend.py` (wired into `camera.py`, `camera_video.py`,
  `notes_capture.py`) removes the `pipewiresrc` `image-orientation` tag so
  `gtk4paintablesink` no longer applies a second rotation on top of the app's
  `videoflip`.
- **Saved stills:** upright on all 6 sensors; `jpegenc`/`appsink` ignore the
  orientation tag, so the tag-strip fix corrects the viewfinder without
  changing upright still output. This closes the 2026-12-25 still-capture
  blocker and saved-picture orientation open item.
- **Authoritative DT rotations (6/6):** `s5kgw1=270`, `s5k3m5=90`, `hi846=270`,
  `gc2375h=90`, `imx471=270`, `gc8054=90`.
- **Evidence:** `build/orch-20261226/r3/reports/r3-cam-capture-audit.md`,
  `r3-fix-camera-tagstrip.md`, `r3-final-deploy-verify.md`, and
  `build/orch-20261226/r4/reports/r4-final-deploy-verify.md`. Fix commits:
  `6db1a57d3` (nightly) / `9b2a391f4` (integration); R4 verification code
  commits `d627a702c` / `636aeed13`.
