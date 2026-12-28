<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# qcom-camss Pipeline Handler — Design & Implementation Guide

## Executive Summary

There are **two approaches** to getting libcamera working with Qualcomm CAMSS:

| Approach | Effort | Status | Recommendation |
|----------|--------|--------|----------------|
| **A. Patch `simple` pipeline handler** | 1 line | Proven on this device | **Use this now** |
| **B. Dedicated `qcom-camss` pipeline handler** | High | Design below | Future upstream work |

**Approach A** (the patch in `../patches/`) is what upstream libcamera did for
DragonBoard 410c/820c (patchwork patch 10045) and what was previously built and
user-verified on this device (see `kernel-pack/libcamera/CHANGES-v4.md`).
It works because the CAMSS media graph topology (sensor → CSIPHY → CSID → VFE →
video) matches the simple handler's linear-path model.

**Approach B** (this directory) documents what a dedicated handler would need.
It is provided as reviewable source for future development and upstream
submission.

---

## Approach A: Patch the Simple Pipeline Handler (Recommended)

### What it does

1. Adds `"qcom-camss"` to `supportedDevices[]` in `simple.cpp`
2. The simple handler's breadth-first search finds paths:
   `sensor → msm_csiphyN → msm_csidN → msm_vfeN_rdiM → msm_vfeN_videoM`
3. Raw Bayer frames are captured via the VFE RDI (Raw Dump Interface) path
4. A **software ISP** (CPU debayer + 3A algorithms) converts raw to usable formats

### What's needed beyond the 1-line patch

The simple handler captures **raw Bayer** frames. To get usable images you need:

1. **Software ISP** — debayer (Bayer → RGB), implemented in
   `src/libcamera/pipeline/simple/software_isp.cpp` + `debayer_cpu.cpp`.
   Prior art exists in `kernel-pack/libcamera/patches-v4/`.

2. **IPA module** — `ipa_soft_simple.so` loaded with the tuning files from
   `../ipa/qcom-camss/`. Provides AE/AWB/AF algorithms.

3. **Camera sensor helper** — gain/exposure register mappings per sensor,
   in `camera_sensor_helper.cpp`. Prior art in `kernel-pack/libcamera/patches-v4/`.

4. **Camera sensor properties** — pixel rate, CIS-2 bus type, etc.,
   in `camera_sensor_properties.cpp`.

### Build & deploy

```bash
# 1. Get libcamera source (match installed version)
git clone https://git.libcamera.org/libcamera/libcamera.git
cd libcamera
git checkout v0.7.2  # or matching version

# 2. Apply the qcom-camss patch
patch -p1 < ../patches/0001-simple-pipeline-add-qcom-camss.patch

# 3. Add software ISP + sensor helpers (from kernel-pack/libcamera/patches-v4/)
#    These are substantial modifications — see CHANGES-v4.md for details.

# 4. Build
meson setup build -Dpipelines=simple -Dipas=soft_simple
ninja -C build

# 5. Deploy to phone
scp build/src/libcamera/libcamera.so.0.7.2 root@phone:/usr/lib64/
scp build/src/ipa/soft_simple/ipa_soft_simple.so root@phone:/usr/lib64/libcamera/ipa/
scp ../ipa/qcom-camss/*.yaml root@phone:/usr/share/libcamera/ipa/qcom-camss/
```

---

## Approach B: Dedicated qcom-camss Pipeline Handler (Design)

A dedicated handler would be appropriate when:
- The VFE ISP hardware is used (not just RDI raw dump)
- Hardware-assisted 3A statistics are available from the ISP
- Multiple concurrent streams per sensor are needed
- Zero-copy / DMA-buf sharing with other subsystems is required

### Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    qcom-camss Pipeline Handler               │
│                                                              │
│  ┌──────────┐    ┌──────────┐    ┌──────────┐    ┌────────┐ │
│  │  Sensor  │───▶│ CSIPHY   │───▶│  CSID    │───▶│  VFE   │ │
│  │ (subdev) │    │ (subdev) │    │ (subdev) │    │(subdev)│ │
│  └──────────┘    └──────────┘    └──────────┘    └───┬────┘ │
│                                                       │      │
│                          ┌─────────────────────────────┼──┐ │
│                          │     VFE output paths        │  │ │
│                          │  ┌──────┐  ┌──────┐         │  │ │
│                          │  │ RDI  │  │ PIX  │         │  │ │
│                          │  │ raw  │  │proc  │         │  │ │
│                          │  └──┬───┘  └───┬──┘         │  │ │
│                          └─────┼──────────┼────────────┘  │ │
│                                │          │                │ │
│                          ┌─────▼──┐  ┌────▼─────┐          │ │
│                          │video0  │  │ video1   │          │ │
│                          │(raw)   │  │(processed)│          │ │
│                          └────────┘  └──────────┘          │ │
└─────────────────────────────────────────────────────────────┘
```

### Key differences from `simple` handler

| Aspect | Simple handler | Dedicated qcom-camss |
|--------|---------------|----------------------|
| Graph traversal | Generic BFS | CAMSS-specific topology knowledge |
| VFE configuration | Passthrough format | Explicit RDI vs PIX path selection |
| ISP parameters | None (raw only) | VFE register programming for processing |
| 3A statistics | Software (from frames) | Hardware (from VFE stats output) |
| Buffer management | Generic V4L2 | CAMSS-specific (CMA, ion, DMA-buf) |
| Multi-stream | Limited | Full (RDI + PIX concurrent) |

### Files

| File | Purpose |
|------|---------|
| `qcom-camss.h` | Class declarations, data structures |
| `qcom-camss.cpp` | Pipeline handler implementation |
| `meson.build` | Build system integration |

### Implementation status

**These are skeleton files** — they define the interface and structure but do
not contain a complete implementation. A full implementation requires:

1. **VFE hardware programming** — register-level control of the VFE 680 ISP
   (demosaic, gamma, color correction, noise reduction blocks). This is
   substantial — the VFE has hundreds of configuration registers.

2. **3A statistics parsing** — the VFE can output hardware-computed AE/AWB/AF
   statistics. Parsing these and feeding them to the IPA requires understanding
   the VFE stats buffer format.

3. **CAMSS-specific buffer management** — Qualcomm platforms often have
   specific CMA/ion heap requirements for camera buffers.

4. **C-PHY support** — the s5kgw1 uses C-PHY (3-phase), which needs special
   CSIPHY configuration not needed by D-PHY sensors.

### Recommendation

**Start with Approach A** (patched simple handler + software ISP). It is proven
on this device and gets cameras working end-to-end. A dedicated handler can be
developed incrementally later, reusing the IPA tuning files and sensor helpers
that already exist.

The skeleton files in this directory serve as:
- Documentation of the pipeline handler interface
- A starting point for future dedicated handler development
- Reviewable source showing what a qcom-camss handler would look like
