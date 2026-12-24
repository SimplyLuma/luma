# Camera Userspace — Reviewable Source

**Device:** Realme 6 Pro (RMX2061) / `reatoll` — Qualcomm SM7125 (Snapdragon 720G)
**Kernel:** Linux 7.3.3-sm7125 (mainline + Luma patches)
**Goal:** End-to-end camera support with everything built from reviewable source.

---

## Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│                        Application Layer                          │
│                   prairie-camera (GStreamer)                      │
└─────────────────────────────┬────────────────────────────────────┘
                              │ libcamerasrc (GStreamer plugin)
┌─────────────────────────────▼────────────────────────────────────┐
│                          libcamera                                │
│  ┌──────────────────┐  ┌─────────────────────────────────────┐  │
│  │ Pipeline Handler  │  │ IPA (Image Processing Algorithms)   │  │
│  │                   │  │                                     │  │
│  │ simple (patached) │  │ ipa_soft_simple.so                  │  │
│  │ + qcom-camss      │  │ ├── BlackLevel                      │  │
│  │   in supported    │  │ ├── Awb (bayes)                     │  │
│  │   devices         │  │ ├── Ccm                             │  │
│  │                   │  │ ├── Agc                             │  │
│  │ + software ISP    │  │ └── Af (s5kgw1, s5k3m5)             │  │
│  │   (debayer_cpu)   │  │                                     │  │
│  └────────┬──────────┘  └─────────────────────────────────────┘  │
└───────────┼──────────────────────────────────────────────────────┘
            │ V4L2 / Media Controller API
┌───────────▼──────────────────────────────────────────────────────┐
│                     Kernel (Linux 7.3.3)                          │
│                                                                   │
│  Sensors (I2C/CCI)          CAMSS Platform Driver                 │
│  ├── s5kgw1  (12-002d)      ├── CSIPHY ×4 (msm_csiphy0-3)        │
│  ├── hi846   (14-0022)      ├── CSID ×3   (msm_csid0-2)          │
│  ├── imx471  (13-0010)      ├── VFE ×3    (msm_vfe0-2)           │
│  ├── s5k3m5  (13-002d)      │   ├── rdi0-3 (raw dump)            │
│  ├── gc2375h (14-0017)      │   └── pix    (processed)           │
│  ├── gc8054  (12-0010)      └── video ×12 (msm_vfe{0,1,2}_video*) │
│  └── bu64253 ×2 (actuators)                                      │
└───────────────────────────────────────────────────────────────────┘
```

---

## Directory Structure

```
userspace/
├── README.md                          ← this file
├── libcamera/
│   ├── patches/
│   │   └── 0001-simple-pipeline-add-qcom-camss.patch
│   ├── ipa/
│   │   └── qcom-camss/
│   │       ├── README.md              ← tuning parameter documentation
│   │       ├── s5kgw1.yaml            ← rear main 64MP (with AF)
│   │       ├── s5k3m5.yaml            ← rear tele 13MP (with AF)
│   │       ├── imx471.yaml            ← front 16MP
│   │       ├── gc8054.yaml            ← front ultra-wide 8MP
│   │       ├── gc2375h.yaml           ← rear depth 2MP
│   │       └── hi846.yaml             ← rear ultra-wide 8MP
│   └── pipeline/
│       └── qcom-camss/
│           ├── README.md              ← design doc (2 approaches)
│           ├── qcom-camss.h           ← skeleton header
│           ├── qcom-camss.cpp         ← skeleton implementation
│           └── meson.build            ← build integration
├── wireplumber/
│   ├── README.md
│   └── 41-luma-camera-devices.conf
└── systemd/
    ├── README.md
    ├── luma-camera-bringup.sh
    └── luma-camera-bringup.service
```

---

## Quick Start: Get Cameras Working

### Step 1: Kernel (already done)

The kernel media graph is fully populated — 27 subdevs, 14 video nodes,
39 entities, 99 links. All 6 sensors + 2 actuators probed.

### Step 2: Camera bring-up service

```bash
# Install and enable on phone:
cp systemd/luma-camera-bringup.sh /usr/bin/
cp systemd/luma-camera-bringup.service /usr/lib/systemd/system/
systemctl daemon-reload
systemctl enable --now luma-camera-bringup.service
```

### Step 3: libcamera with qcom-camss support

**Option A (recommended): Patch the simple pipeline handler**

```bash
# On build machine:
git clone https://git.libcamera.org/libcamera/libcamera.git
cd libcamera && git checkout v0.7.2
patch -p1 < ../patches/0001-simple-pipeline-add-qcom-camss.patch

# Also needed: software ISP + sensor helpers
# (see kernel-pack/libcamera/patches-v4/ for prior art)

meson setup build -Dpipelines=simple
ninja -C build

# Deploy to phone:
scp build/src/libcamera/libcamera.so.0.7.2 root@phone:/usr/lib64/
scp build/src/ipa/soft_simple/ipa_soft_simple.so root@phone:/usr/lib64/libcamera/ipa/
```

**Option B: Build dedicated qcom-camss handler** (future work, see
`libcamera/pipeline/qcom-camss/README.md`)

### Step 4: Install IPA tuning files

```bash
ssh root@phone 'mkdir -p /usr/share/libcamera/ipa/qcom-camss'
scp libcamera/ipa/qcom-camss/*.yaml root@phone:/usr/share/libcamera/ipa/qcom-camss/
```

### Step 5: WirePlumber / PipeWire

```bash
# Install configs:
scp wireplumber/41-luma-camera-devices.conf root@phone:/usr/share/wireplumber/wireplumber.conf.d/

# Start user services (in GUI session):
ssh user@phone 'systemctl --user enable --now wireplumber pipewire'
```

### Step 6: Test

```bash
# On phone:
libcamera-hello --list-cameras    # Should list 6 cameras
libcamera-hello -c 0              # Capture from first camera

# Or via GStreamer:
gst-launch-1.0 libcamerasrc ! autovideosink
```

---

## Current State vs. Goal — VERIFIED ON DEVICE (2026-12-24)

| Component | Status | Notes |
|-----------|--------|-------|
| Kernel CAMSS driver | ✅ Done | 39 entities, 99 links, all sensors probed |
| Kernel sensor drivers | ✅ Done | 6/6 sensors + 2 actuators, all loaded |
| Camera bring-up script | ✅ Done | On phone at `/usr/bin/luma-camera-bringup.sh` |
| Camera bring-up systemd | 📝 This PR | Service file created, not yet deployed |
| libcamera qcom-camss patch | ✅ **Already on phone** | Luma build 0.7.2-2.luma.4 includes it |
| libcamera software ISP | ✅ **Working on phone** | EGL debayer active, frames capturing |
| IPA tuning files | ✅ **Deployed on phone** | 6 sensors at `/etc/libcamera/ipa/simple/` |
| WirePlumber config | ✅ On phone | Reviewed + documented here |
| PipeWire libcamera SPA | ✅ Installed | `libspa-libcamera.so` present |
| **Camera capture test** | ✅ **PASSING** | All 6 cameras, frame captured, debayered |
| prairie-camera integration | ⏳ Pending | Needs PipeWire user session + GUI test |

### Verified Working (2026-12-24)

```
$ LIBCAMERA_LOG_LEVELS='*:INFO' gst-launch-1.0 libcamerasrc ! fakesink

✅ "Successful match for media device qcom-camss"
✅ 6/6 cameras registered:
   ├── imx471.yaml  → /base/soc@0/cci@ac4a000/i2c-bus@1/camera@10  (front 16MP)
   ├── hi846.yaml   → /base/soc@0/cci@ac4b000/i2c-bus@0/camera@22  (rear UW 8MP)
   ├── gc2375h.yaml → /base/soc@0/cci@ac4b000/i2c-bus@0/camera@17  (rear depth 2MP)
   ├── s5k3m5.yaml  → /base/soc@0/cci@ac4a000/i2c-bus@1/camera@2d  (rear tele 13MP)
   ├── s5kgw1.yaml  → /base/soc@0/cci@ac4a000/i2c-bus@0/camera@2d  (rear main 64MP)
   └── gc8054.yaml  → /base/soc@0/cci@ac4a000/i2c-bus@0/camera@10  (front UW 8MP)
✅ Frame captured: 1920x1080 PNG (304 MB raw → PNG)
✅ EGL debayer: 30 frames in 283ms (~106 fps, Mesa freedreno FD618)
✅ IPASoftAwb + IPASoftExposure running
✅ Tuning files loaded from /etc/libcamera/ipa/simple/*.yaml
```

### IPA Tuning File Deployment

The correct path on this phone is **`/etc/libcamera/ipa/simple/`** (not
`/usr/share/libcamera/ipa/simple/` which is read-only). All 6 tuning files
are already deployed there and being loaded by libcamera.

To update tuning files:
```bash
scp *.yaml root@phone:/etc/libcamera/ipa/simple/
```

---

## Prior Art Reference

Extensive prior work exists in the project:

| Location | Contents |
|----------|----------|
| `kernel-pack/libcamera/patches-v4/` | Modified libcamera source (simple.cpp, debayer_cpu.cpp, af_contrast.cpp, etc.) |
| `kernel-pack/libcamera/tuning/` | Original IPA tuning YAMLs + factory chromatix conversions |
| `kernel-pack/libcamera/CHANGES-v4.md` | Detailed changelog of all libcamera modifications |
| `kernel-pack/libcamera/lc-af-src-v4.tar.gz` | Complete libcamera source tree (v0.8.0-based) |
| `subsystems/cameras/cam-refine/` | Latest AF tuning (v6) + debayer improvements |
| `subsystems/cameras/cameras/cam9/` | Kernel module sources + minimal tuning |
| `kernel-pack/tools/chromatix2libcamera/` | Go tool: chromatix → libcamera YAML converter |

---

## Blob Audit

See [BLOB_AUDIT.md](BLOB_AUDIT.md) for the complete audit of proprietary
vs. reviewable components in the camera stack.
