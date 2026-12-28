<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Camera Research — reatoll

**Device:** Realme 6 Pro (RMX2061), Qualcomm SM7125

**Scope:** CAMSS/libcamera research notes and reviewable source fragments.
This is not a qualified six-camera stack or a current on-device test report.

## Files Actually Present

| Path | Contents/status |
|------|-----------------|
| `BLOB_AUDIT.md` | Historical camera/firmware audit notes; read with the limitations below |
| `libcamera/0001-simple-pipeline-add-qcom-camss.patch` | Simple-pipeline patch for review |
| `libcamera/README.md` | Patch-specific notes |
| `libcamera/pipeline/qcom-camss/README.md` | Dedicated-pipeline design notes |
| `libcamera/pipeline/qcom-camss/qcom-camss.cpp` | Skeleton implementation, not a complete pipeline handler |
| `libcamera/pipeline/qcom-camss/qcom-camss.h` | Skeleton interface |
| `libcamera/pipeline/qcom-camss/meson.build` | Build-integration fragment for the skeleton |

Older versions of this README listed IPA YAML files, WirePlumber configuration,
systemd units, complete sensor helpers, and external prior-art archives. Those
files are **not present in this directory** and the old copy/deploy instructions
were removed rather than presenting them as current source.

## Architecture Under Investigation

The intended path is:

`application -> libcamera simple/dedicated pipeline -> V4L2/media controller -> CAMSS -> sensor`

Software ISP/debayer and IPA tuning are separate research topics. A media-graph
entry, a probes-success log, a registered camera, and an actual captured frame
are different evidence levels; none alone proves the entire chain.

## Evidence Status

| Item | Supported statement |
|------|---------------------|
| Earlier camera bring-up | Limited/default-camera evidence exists in the prior review; it is not a current six-of-six capture pass |
| Kernel CAMSS/sensor graph | Historical notes describe the graph; round 2 did not rerun hardware enumeration or capture |
| Simple-pipeline patch | Source is present for review; no round-2 libcamera build or on-device deployment was performed |
| Dedicated qcom-camss pipeline | Design notes and skeleton files only; completeness and hardware behavior are unproven |
| IPA tuning and WirePlumber | No corresponding payload files are present in the current research directory |
| Prairie-camera/GUI integration | Not validated here |

## Build and Test Requirements

Use the patch-specific notes in `libcamera/README.md` and the design notes in
`libcamera/pipeline/qcom-camss/README.md`; do not follow removed commands that
reference absent files. A future qualification change must record the exact
kernel/libcamera builds and separately test enumeration, each intended sensor,
raw capture, debayer/IPA behavior, and GUI integration on the phone.

## Limitations

- No current evidence here proves that all six sensors capture frames.
- The dedicated pipeline source is a skeleton, not a finished driver.
- Historical performance numbers and “verified on device” blocks were removed
  because the current review did not reproduce them.
- Third-party libcamera/kernel notices remain controlling. These notes do not
  relicense upstream code or any donor firmware.
- Direct decompilation-derived material elsewhere in the research tree is
  covered by [PROVENANCE-BLOCKED.md](../PROVENANCE-BLOCKED.md).
