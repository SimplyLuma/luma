# Reatoll (Realme 6 Pro) Waydroid device patches

These patches apply to `device/waydroid/waydroid` at the pinned revision
`2234f4b75220be7065546a2a23f9a4091b8c77d4` (see
`config/android/waydroid-source.env`), on top of the generic Prairie patches in
`patches/android-device-waydroid/`. They are **reatoll-specific**: they add the
Realme 6 Pro (SM7125, Adreno 618) device configuration to the aarch64 Waydroid
image. Apply them only for a reatoll target build
(`LUMA_WAYDROID_DEVICE=reatoll`); the generic Prairie image does not take them.

## Geometry source of truth

The display-cutout geometry is the native Shell profile
`config/mobile/display-geometry/realme-reatoll.json` (1080x2400 panel: a
253x108 top-left camera pill and three 93x93 corner exclusions). The Android-side
`bars.json` is **derived** from that profile by
`scripts/mobile/build-reatoll-bars.py` and pinned at
`config/mobile/bars/realme-reatoll-bars.json`, so the Shell and Android can never
drift. The cutout is **not** hidden and NotchBarKiller is **not** used; the
status bar and app content avoid the rects through the DisplayCutout API and the
Luma host-inset properties.

## Patch order

1. `0001-luma-reatoll-bars-json.patch` — installs `bars.json` into
   `/vendor/etc/luma/bars.json` and an init script that propagates the
   safe-area insets into the `persist.luma.*` properties the framework reads
   (same mechanism as `android-frameworks-base/0002-luma-host-status-bar-inset`).
2. `0002-luma-reatoll-binder-nodes.patch` — built-in Binder nodes
   (`/dev/binder`, `/dev/hwbinder`, `/dev/vndbinder`, mode 0666) for the
   shared kernel (no binderfs). Pairs with the host
   `luma-waydroid-binder-compat.service`.
3. `0003-luma-reatoll-firmware-mounts.patch` — bind-mounts the host firmware
   store (`/usr/lib/firmware`, owned by `luma-reatoll-firmware`) read-only
   into `/vendor/firmware`. No proprietary blob ships in the image.
4. `0004-luma-reatoll-input-touch.patch` — input/touch configuration for the
   1080x2400 panel; touch avoids the cutout via insets, never clipped/hidden.
5. `0005-luma-reatoll-display-cutout.patch` — odm runtime resource overlay
   declaring the cutout rects and rounded-corner radius to the framework.

## Verification

`devices/realme/reatoll/tests/test_realme_reatoll_waydroid_patches.py` checks that
the patch files are well-formed, that no prebuilt image is referenced and that
no functional cutout-hiding or NotchBarKiller use is added; it runs a real
`git apply --check` against the pinned tree when `LUMA_WAYDROID_SOURCE_ROOT`
is set. `devices/realme/reatoll/tests/test_realme_reatoll_waydroid_bars.py` checks
that the pinned `bars.json` matches a fresh derivation from the
display-geometry profile, that the cutout is not hidden and that its file
name stays unique under `config/`.
