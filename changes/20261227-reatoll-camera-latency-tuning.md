---
type: improvement
component: Phones
packages: [prairie-core-apps, kernel-modules-luma-reatoll, libcamera, libcamera-gstreamer, libcamera-ipa, libcamera-tools, luma-reatoll-platform]
highlight: false
---
Summary: Faster Realme 6 Pro camera capture
Details: Live-preview capture, NULL-gated teardown, and an s5k3m5 power-vote fix remove the capture stalls and switch wedge. Final libcamera IPA tuning preserves the approved color balance while reducing shutter-to-frame latency.
Evidence: Engineering details and regression data follow; this field terminates the release-note Details paragraph.

## Root causes fixed

- **Camera capture and teardown (`camera.py`, commit `08d1241d89ed7e0e3376e92a2ace0f67df1c645b`):** the old still path tore down the preview pipeline, slept and waited for settle frames, performed blocking main-thread state transitions, and used explicit GC/paintable lifetimes that exposed teardown races and the `gtk4paintablesink` panic. When still and preview dimensions match, the new path keeps the preview stream alive, takes a generation-guarded one-shot pad-probe snapshot, and performs crop/scale/rotation, quality-95 JPEG encode, write/fsync, and publish off the GTK main thread. A bounded timeout/fallback, switch/suspend/close cancellation, dedicated encode and teardown executors, bus/signal cleanup, paintable detachment, and confirmed-`NULL` gating harden the lifecycle. The separate high-resolution still path remains intact when dimensions differ.
- **Accessible-state critical (`camera_surface.py:398`, same commit):** pass `Gtk.AccessibleTristate.TRUE/FALSE` for `Gtk.AccessibleState.SELECTED`, removing the `g_value_get_int: assertion 'G_VALUE_HOLDS_INT (value)' failed` warning.
- **Shared sensor rail (`drivers/media/i2c/s5k3m5.c`, kernel commit `3829a35b3219c33ecbb6de45d76da51fa71e57b0`):** another sensor could raise shared `vreg_l2p`/VDDD from 1.056 V to 1.20 V while `s5k3m5` remained live during the former 1000 ms autosuspend window without its own voltage vote. The driver now claims 1,056,000 uV before regulator enable with the validated `-EINVAL` retry, waits 1000–1500 us for rail settle, releases the vote on every power-error/power-down path, uses `pm_runtime_put_sync()`, and removes autosuspend. This addresses the dead-stream/`-EPIPE` power-sequencing collision.
- **Simple IPA (`libcamera 0.7.2-2.luma.6`, commit `531e0b704f74197cdd296ba1671dead79dc1e0f5`):** patch `0006` supplies the missing sensor black-level/analogue-gain helpers and corrects `s5k3m5` to its linear 1–16 control mapping. Patch `0008` adds optional AGC exposure target/proportional/max steps/minimum analogue step/digital gain with explicit state initialization and bin-center histogram scaling, Adjust gamma/contrast/saturation defaults, and AWB R/B gain biases. `patches/libcamera-fedora/README.md` already documents both patches and needs no change.

## Local commits and deployed versions

All commits are local only. Neither GitHub nor GitLab was pushed, and canonical `repos/luma` and `repos/linux` were not edited.

| Tree | Commit | Content |
|---|---|---|
| `wt-linux-compile` | `3829a35b3219c33ecbb6de45d76da51fa71e57b0` | `s5k3m5` shared-VDDD power sequencing and synchronous runtime PM |
| `wt-integration` | `6d79827cfde5e659c68ce8b3646117dc69e1cf95` | Package the validated module as `kernel-modules-luma-reatoll` 1.24 |
| `wt-integration` | `531e0b704f74197cdd296ba1671dead79dc1e0f5` | libcamera `0006`/`0008` and `0.7.2-2.luma.6` packaging |
| `wt-integration` | `08d1241d89ed7e0e3376e92a2ace0f67df1c645b` | Camera live capture, teardown hardening, and accessible-state fix |
| `wt-integration` | `b403fb1b8e7a537bba0f5a76a02d5fa192d51543` | Final five-camera IPA tuning and platform 0.7.1-15 |
| `wt-integration` | This change-record commit | Permanent documentation; its exact resulting hash is recorded in the dated project report and `STATE.md` because a commit cannot embed its own hash |

| Deployed item | Version / identity |
|---|---|
| Kernel modules | `kernel-modules-luma-reatoll-7.2.15-1.luma.reatoll1.24.fc44^staging.k3.20261227.01.aarch64`; RPM SHA-256 `e21b9ec5d9bcbdd9a3af41f49351d976ece0fc4c6972d395b25efed3ec93b548` |
| libcamera | `libcamera`, `libcamera-gstreamer`, `libcamera-ipa`, and `libcamera-tools` `0.7.2-2.luma.6` |
| Platform | `luma-reatoll-platform-0.7.1-15.luma.1.fc44^staging.beta2.20261226.05.aarch64`; RPM SHA-256 `a10b55c2bf8d061937ef2bda7408cfd768918f0756e80fa1a6b47ae2243a9e27` |
| Camera application | `prairie-core-apps` source at commit `08d1241d8`; phone verification used the existing `org.projectluma.Camera` hotfix overlay, byte-matched to the integration source; no new app RPM version is claimed |
| Booted deployment | OSTree `666323c3d6e7d3d447534480303530303c152dbcf62202f0244882d4aabc25cb` |

Rollback remains available through previous OSTree deployment `012b7fa59b3ba21836a79f74404584a7eac7bb30e1d407e0add2e24eddc28c7f` and phone backup `/var/tmp/cam-tuning-final-rollback.FBxDMC`. The kernel Image/ABI was not flashed; only the module/package deployment changed.

## Regression evidence

All latency values below are arithmetic means of successful snaps, in milliseconds. `Switch` is the single initial-switch measurement. Baseline and `postrestart2` used the old separate-still pipeline; `part1_gate` and both final runs used the live-capture path. Baseline `new_coredump_count=0` is not a health pass because the run wedged and aborted.

| Run | Snaps OK | Initial switches | Rapid switches | Exit | New coredumps | Outcome |
|---|---:|---:|---:|---:|---:|---|
| `baseline` | 5/25 | 1/5 | 0/5 (4 recorded) | 3 | 0 | `s5kgw1 -> s5k3m5` kernel `Failed to start media pipeline: -32`; subsequent first-frame timeouts; 600 s abort |
| `postrestart2` | 10/10 (2/camera) | 5/5 | 4/5 | 0 | 0 | Five-camera old-path reference; rapid `s5k3m5` timed out: `no first frame within 10000 ms (gen 17->18 ready_gen 17)` |
| `part1_gate` | 50/50 | 5/5 | 5/5 | 0 | 0 | PASS; all error counts zero |
| `final_regression` | 50/50 | 5/5 | 5/5 | 0 | 0 | PASS; all error counts zero; 50 live 720x960 JPEGs |
| `final_regression_confirm` | 50/50 | 5/5 | 5/5 | 0 | 0 | PASS; all error counts zero; 50 live 720x960 JPEGs |

| Run | Camera | Snaps OK | Switch | Shutter→frame | Total→ready | JPEG encode | Disk write |
|---|---|---:|---:|---:|---:|---:|---:|
| `baseline` | `s5kgw1` | 5/5 | 1076.673 | 2004.583 | 2916.313 | 23.028 | 77.391 |
| `postrestart2` | `s5kgw1` | 2/2 | 525.603 | 1846.484 | 2580.886 | 24.478 | 76.050 |
| `postrestart2` | `s5k3m5` | 2/2 | 384.077 | 1246.296 | 1785.371 | 19.307 | 57.718 |
| `postrestart2` | `hi846` | 2/2 | 329.543 | 1638.733 | 2109.437 | 22.979 | 76.898 |
| `postrestart2` | `imx471` | 2/2 | 365.266 | 1220.987 | 1721.263 | 24.129 | 74.943 |
| `postrestart2` | `gc8054` | 2/2 | 442.509 | 1752.416 | 2393.730 | 25.765 | 68.097 |
| `part1_gate` | `s5kgw1` | 10/10 | 590.281 | 131.599 | 292.935 | 44.000 | 21.477 |
| `part1_gate` | `s5k3m5` | 10/10 | 467.538 | 316.939 | 421.691 | 26.290 | 20.142 |
| `part1_gate` | `hi846` | 10/10 | 369.106 | 47.728 | 148.151 | 24.121 | 13.972 |
| `part1_gate` | `imx471` | 10/10 | 349.838 | 117.906 | 232.097 | 23.582 | 21.133 |
| `part1_gate` | `gc8054` | 10/10 | 482.395 | 151.025 | 289.825 | 28.020 | 33.163 |
| `final_regression` | `s5kgw1` | 10/10 | 533.741 | 45.152 | 171.566 | 35.517 | 21.527 |
| `final_regression` | `s5k3m5` | 10/10 | 419.825 | 113.286 | 257.162 | 38.423 | 28.650 |
| `final_regression` | `hi846` | 10/10 | 331.621 | 39.555 | 167.106 | 28.087 | 30.461 |
| `final_regression` | `imx471` | 10/10 | 306.124 | 36.735 | 178.884 | 33.530 | 29.440 |
| `final_regression` | `gc8054` | 10/10 | 463.010 | 39.382 | 162.350 | 30.551 | 19.546 |
| `final_regression_confirm` | `s5kgw1` | 10/10 | 560.001 | 45.719 | 167.105 | 28.367 | 20.043 |
| `final_regression_confirm` | `s5k3m5` | 10/10 | 425.504 | 34.057 | 161.258 | 33.709 | 22.813 |
| `final_regression_confirm` | `hi846` | 10/10 | 436.921 | 35.261 | 152.214 | 28.582 | 18.972 |
| `final_regression_confirm` | `imx471` | 10/10 | 361.106 | 36.162 | 152.023 | 31.632 | 21.228 |
| `final_regression_confirm` | `gc8054` | 10/10 | 451.439 | 36.615 | 170.083 | 31.379 | 21.770 |

Aggregate shutter→frame mean improved `153.039 -> 54.822 -> 37.563` ms and max fell `2916.745 -> 836.685 -> 118.369` ms across Part 1/primary/confirmation. Total→ready mean improved `276.940 -> 187.414 -> 160.537` ms and max fell `3022.870 -> 1010.519 -> 296.930` ms. This is not a claim that every secondary metric improved: aggregate JPEG encode mean/median went `29.203/23.776 -> 33.222/26.022 -> 30.734/24.706` ms; primary total→ready median went `159.672 -> 166.628` ms before confirmation improved to `155.622`; and primary disk-write mean/p90/max regressed while confirmation improved those, with median `20.062 -> 20.592` ms. Full aggregate median/p90/max data and log scans are in `work/cam-tuning/final_regression_artifacts/comparison.md` and `log_scan.json`.

Verification included 24/24 reatoll device tests, 12/12 Phase 2A tests, 84/84 camera-profile tests, `py_compile`, closed-RPM header/payload checks, post-boot native-module/package/camera checks, and independent review. Pytest was unavailable. Final log scans found zero new EPIPE/EBUSY, stalls/dead streams, GLib warnings/criticals, Python tracebacks, timeouts/fallbacks, unexpected fatal signals, or new coredumps. The only SIGABRT match was the old 1970 `upowerd` inventory entry.

## Final IPA tuning

All five tuned files use `blackLevel: 4096`, `proportionalGain: 0.16`, and `maxStep: 0.30`. Adjust values are `gamma / contrast / saturation`; AWB values are `rGainBias / bGainBias`. Canonical files are under `src/luma-reatoll-platform/root/etc/libcamera/ipa/simple/`.

| Camera | AWB R/B | CCM | Adjust | Exposure target | Max digital gain | Min gain step | YAML SHA-256 prefix |
|---|---|---|---|---:|---:|---:|---|
| `s5kgw1` | 1.00 / 1.00 | 6500 K `[1.52,-0.40,-0.12; -0.18,1.32,-0.14; -0.06,-0.46,1.52]` | 2.22 / 1.12 / 1.18 | 2.55 | 2.8 | — | `cb4f93df1cefc5` |
| `s5k3m5` | 1.06 / 1.04 | 6500 K `[1.46,-0.36,-0.10; -0.16,1.30,-0.14; -0.06,-0.40,1.46]` | 2.42 / 1.06 / 1.05 | 2.60 | 5.0 | 1.05 | `32d878c4df4d82` |
| `hi846` | 1.02 / 0.96 | 6500 K `[1.48,-0.38,-0.10; -0.16,1.30,-0.14; -0.06,-0.42,1.48]` | 2.25 / 1.10 / 1.12 | 2.55 | 2.8 | 0.52 | `8dc7ecd32828c8` |
| `imx471` | 1.06 / 1.04 | Factory multi-CT, 8 points from 2100–7200 K, unchanged | 2.28 / 1.08 / 0.95 | 2.55 | 4.0 | — | `36fca35b096a` |
| `gc8054` | 1.06 / 1.02 | Factory multi-CT, 7 points from 2500–7200 K, unchanged | 2.30 / 1.08 / 0.92 | 2.60 | 4.2 | — | `862293ccdb62` |

`s5kgw1` and `hi846` are locked at Iteration 2; `s5k3m5`, `imx471`, and `gc8054` at Iteration 3. `gc2375h.yaml` was not tuned or modified; its SHA-256 remains `85a6e95211a74e67edc5392ec32160d829b03a475504f227e0071a2e345bb279`.

## User sign-off and remaining noise

On 2026-12-27 the user reviewed the final tuned JPEGs and approved the colors: **color balance, white balance, and saturation are good**. The user noted residual noise and asked whether it could be improved.

The documented diagnosis is high-gain indoor shot/read noise amplified at the `again=16x` operating point visible in the IPA diagnostic logs, with digital gain enabled up to the final per-camera `maxDigitalGain` budget of **2.8–5.0x**; actual `dgain` remains scene- and frame-dependent. This is not the quality-95 JPEG encode: the live path in `camera.py` explicitly sets `jpegenc quality=95`, and `DebayerEGL` performs debayer/statistics processing with no denoise pass. The note is a source- and log-supported diagnosis for future work, not a claim that every final frame ran at every maximum gain or that noise has been eliminated.

Concrete future options, requiring fresh image and latency validation:

1. Evaluate increasing `imx471` `fll_def` (current mode value 1308) for the requested approximately 58→30 fps frame-duration trade-off, permitting longer exposure and lower analogue/digital gain.
2. Evaluate a higher-resolution binned sensor mode followed by downscale to average noise, measuring the additional ISP/encode latency.
3. Evaluate a chroma-denoise pass before JPEG encode, with detail-preservation and latency gates.

## Evidence paths

Paths are relative to the build host's `luma-project/` directory unless absolute:

- Change record: `build/orch-20261225/wt-integration/changes/20261227-reatoll-camera-latency-tuning.md`
- Dated report: `build/reports/2026-12-27/camera-latency-tuning-summary.md`
- Live append-only status: `simplyluma/STATE.md`
- Baseline/reference/final JSON: `work/cam-tuning/{baseline_results.json,postrestart2_results.json,part1_gate_results.json,final_regression_results.json,final_regression_confirm_results.json}`
- Full comparison, log scan, final samples, deployment and build verification: `work/cam-tuning/final_regression_artifacts/` (recursive `SHA256SUMS` verified 35/35)
- RPM/build evidence: `work/cam-tuning/final-3829a35b/`
- Gain/debug evidence: `work/cam-tuning/part2_debug_audit/` and `work/cam-tuning/part2_iter{1,1_lit,2,3}_artifacts/`
- Final JPEGs and pixel statistics on the local workstation: `<workspace>/.scratch-cam/tuning/final/`; images are referenced as evidence only and are not committed here
- Libcamera patch guide: `build/orch-20261225/wt-integration/patches/libcamera-fedora/README.md`
