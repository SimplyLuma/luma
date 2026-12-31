<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# libcamera IPA Tuning Files — qcom-camss (Realme 6 Pro / reatoll)

## Overview

These YAML files are **Image Processing Algorithm (IPA)** configuration files for
libcamera's software ISP, used with the `simple` pipeline handler patched for
`qcom-camss` (see `../../patches/`). They provide per-sensor tuning parameters
for the 3A algorithms (Auto Exposure, Auto White Balance, Auto Focus) and image
quality modules (Black Level, Color Correction Matrix).

**Provenance:** Factory-derived from Qualcomm CamX chromatix tuning files
extracted from the vendor Android firmware, converted to libcamera IPA format
using `go-chromatix2libcamera` (see `kernel-pack/tools/chromatix2libcamera/`).
All values are reviewable — they are data, not code.

## Files

| File | Sensor | Role | AF | Notes |
|------|--------|------|-----|-------|
| `s5kgw1.yaml` | Samsung S5KGW1 | Rear main 64MP | Yes | v6 tuning, AF-optimized |
| `s5k3m5.yaml` | Samsung S5K3M5SX | Rear tele/macro 13MP | Yes | v6 tuning, AF-optimized |
| `imx471.yaml` | Sony IMX471 | Front 16MP | No | Fixed-focus front camera |
| `gc8054.yaml` | GalaxyCore GC8054 | Front ultra-wide 8MP | No | Fixed-focus |
| `gc2375h.yaml` | GalaxyCore GC2375H | Rear depth 2MP | No | Depth sensor, fixed-focus |
| `hi846.yaml` | Hynix HI846 | Rear ultra-wide 8MP | No | Fixed-focus |

## Algorithm Blocks Explained

### `BlackLevel`
Subtracts the sensor's dark current / black level offset from raw pixel values.
- `blackLevel: 4096` — measured 64 at 10-bit, scaled to 16-bit (64 × 64 = 4096).
  All six sensors on this device measure the same black level.

### `Awb` (Auto White Balance)
Bayesian AWB algorithm with factory-calibrated colour gains.
- `algorithm: bayes` — uses the Bayesian AWB framework.
- `AwbMode` — correlated colour temperature (CCT) search ranges per lighting mode.
- `colourGains` — `[R/G, B/G]` gain pairs at specific colour temperatures.
  These are the **grey-locus points** from the factory chromatix calibration,
  specific to each sensor module on this exact device.
- `priors` — illuminant plausibility priors by scene luminance (lux).
  Helps the algorithm pick the right CCT estimate in mixed lighting.

### `Ccm` (Color Correction Matrix)
3×3 matrix transforming sensor-native RGB to sRGB/Rec.709.
- Single CT entry at 6500K (D65 illuminant).
- For sensors where the vendor CCM is identity in chromatix, a neutral
  +20% saturation matrix is used (Rec.709 luminance preserved).
- **Not a measured calibration** — placeholder pending proper tuning.

### `Agc` (Auto Gain Control / Auto Exposure)
Empty block — uses libcamera defaults. Controls exposure time and analog gain
to achieve target luminance.

### `Af` (Auto Focus) — s5kgw1 and s5k3m5 only
Contrast-detection AF tuning for the two actuator-equipped sensors.
- `step_coarse: 1.5` — coarse scan step size (in lens driver units).
  **Do not raise above 1.5** without a proper lens map — far-focus peaks
  fall between samples at higher step sizes (see CHANGES-v4.md note 11).
- `step_fine: 0.25` — fine scan step size near peak contrast.
- `contrast_ratio: 0.65` — threshold for scene-change detection.
- `retrigger_ratio: 0.6` — contrast delta that triggers a rescan.
- `retrigger_delay: 25` — frames to wait before retriggering (~0.8s at 30fps).
- `max_slew: 4.0` — maximum lens slew rate.
- `step_frames: 1` — frames to settle at each AF scan position.

### `Adjust`
Empty block — placeholder for future tuning (gamma, noise reduction, etc.).

## Installation

```bash
# On the phone (as root) — the correct path is /etc/libcamera/, not /usr/share/:
mkdir -p /etc/libcamera/ipa/simple
cp *.yaml /etc/libcamera/ipa/simple/
```

**Note:** `/usr/share/libcamera/ipa/simple/` is read-only on the Luma phone
(image-based deployment). libcamera searches `/etc/libcamera/ipa/` first,
which is writable. All 6 tuning files are already deployed there and verified
loading (see `Using tuning file /etc/libcamera/ipa/simple/<sensor>.yaml` in
libcamera debug logs).

## Sensor Gain Encodings (for CameraSensorHelper)

| Sensor | Gain mapping | Code for 1.0× | Code for max |
|--------|-------------|---------------|--------------|
| s5kgw1 | Linear, code × 32 | 32 | 512 (16×) |
| s5k3m5 | Linear, code × 32 | 32 | 512 (16×) |
| gc8054 | Linear Q10, code × 1024 | 1024 | 16384 (16×) |
| gc2375h | Linear, code × 64 | 64 | 1023 (~16×) |
| hi846 | Linear, 1 + code/16 | 0 | 240 (~16×) |
| imx471 | 1024/(1024−code) | 0 | 683 (3×) |

These mappings are implemented in `camera_sensor_helper.cpp` (see
`../../../mainline/` for the kernel driver sources).
