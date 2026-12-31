<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Enrollment & Authentication Flows

## Sensor Bring-Up (once per session)

```
open("/dev/goodix_fp")           → single fd for entire session
ioctl(GF_IOC_ENABLE_POWER)       → regulator on
ioctl(GF_IOC_RESET)              → reset pulse
usleep(20ms)
ioctl(GF_IOC_ENABLE_SPI_CLK, 1)  → SPI clock enable
usleep(500ms)                    → sensor boot settle
ioctl(GF_IOC_ENABLE_IRQ)         → IRQ forwarding on
```

## TA Boot Cascade (once per TA instance)

Must run in this exact order. Running on a warm TA causes failures.

```
Step  Command  Entry  Size   Description
───   ───────  ─────  ─────  ──────────────────────────────────────
 1    109      2      0x100  HMAC key relay (from keymaster TA)
 2    1000     1      0x208  DETECT_SENSOR (1062 → reboot required)
 3    1001     1      0x158  INIT (fw_info, OTP)
 4    1104     1      0x74   GET_OTP_DATA
 5    1005     1      0x64   INIT_FINISHED (rebuild finger index)
 6    1017     1      0x60   SCREEN_ON
 7    1016     1      0x50000 irq_capture × 2 (baseline polls)
 8    1014     1      0x64   SET_ACTIVE_GROUP (gid=0)
```

**Critical**: The supplicant must be running BEFORE the TA boots. The TA
immediately issues file service requests during INIT.

## Enrollment Flow

```
┌──────────────────────────────────────────────────────────────┐
│ 1. SET_ACTIVE_GROUP (1014)                                   │
│    gid = target group, path = "/data/vendor_de/0/fpdata"     │
│    ⚠ Only when slot table is empty (loader pass clears it)   │
├──────────────────────────────────────────────────────────────┤
│ 2. PRE_ENROLL (1006)                                         │
│    Send: all-zero 0x68 bytes                                 │
│    Recv: challenge (nonce) u64 @ rsp+0x60                    │
│    Zero nonce = abort                                        │
├──────────────────────────────────────────────────────────────┤
│ 3. Build HAT (69 bytes)                                      │
│    version@0, challenge LE@1, user_id LE@9,                  │
│    auth_id LE@17, auth_type BE@25 (=0),                      │
│    timestamp BE@29, HMAC-SHA256@37                           │
│    Scenario A: challenge-only (signature zero, auth_type=0)  │
│    On error 1057: retry once with empty-key HMAC             │
├──────────────────────────────────────────────────────────────┤
│ 4. ENROLL (1007) — arm enrollment                            │
│    gid u32 @ +0x0c                                           │
│    version echo byte @ +0x69 (must equal hat[0])             │
│    HAT[69] @ +0x6a                                           │
│    Errors 1055/1056/1057/1118 = client layout bug, STOP      │
├──────────────────────────────────────────────────────────────┤
│ 5. IRQ Pump Loop (~120ms interval)                           │
│    Send irq_capture (1016, 0x50000, persistent buffer)       │
│    Mirror response back into buffer (IN/OUT pump)            │
│    Re-seed step=1 @ +0x4ff9c when step not in {2..6}         │
│    User taps sensor → TA captures frames                     │
├──────────────────────────────────────────────────────────────┤
│ 6. Wait for Completion Flip                                  │
│    op == 52 (@ +0x64) AND mode == 2 (@ +0x68)                │
│    → fid = u32 LE @ flip_payload + 0x4fcc4                   │
│    (fid is random per enrollment, generated in-TA)           │
├──────────────────────────────────────────────────────────────┤
│ 7. SAVE (1012) — persist template                            │
│    {0@0, 1000@+4, sub 9@+8, gid@+0x60, fid@+0x64}           │
│    Size 0x6c                                                 │
│    TA: get_finger_status(gid,fid) → status must be 2         │
│        → get_finger_pdu → set_status(1) → persist via GPFS   │
│    RSP: echoed fid @ +0x50; 1047 = no such finger            │
│    ⚠ Fail-closed save guard BEFORE sending 1012              │
├──────────────────────────────────────────────────────────────┤
│ 8. POST_ENROLL (1008) — finalize                             │
│    Only AFTER successful SAVE                                │
├──────────────────────────────────────────────────────────────┤
│ 9. ENUMERATE (1015) — verify                                 │
│    RSP: count@+0x60, fid[]@+0x64, gid[]@+0x8c                │
└──────────────────────────────────────────────────────────────┘
```

## Authentication Flow (Verify/Identify)

```
┌──────────────────────────────────────────────────────────────┐
│ 1. SET_ACTIVE_GROUP (1014) — only if slot table empty        │
├──────────────────────────────────────────────────────────────┤
│ 2. Baseline irq_capture poll                                 │
├──────────────────────────────────────────────────────────────┤
│ 3. AUTHENTICATE (1010) — one-shot arm                        │
│    {0@0, sub 1@+8, gid@+0x60, 8B zeros@+0x68, op_id@+0x70}  │
│    Size 0x78                                                 │
│    Fresh 1010 per attempt (one-shot, not persistent)         │
├──────────────────────────────────────────────────────────────┤
│ 4. IRQ Pump Loop (~120ms interval)                           │
│                                                              │
│    ┌─ op == 52 (@ +0x64): MATCH                              │
│    │   matched_fid = u32 @ +0x4fcc4                          │
│    │   Compare to candidate fids → report match/no-match     │
│    │                                                          │
│    ├─ result == 1064: MATCH_FAIL_AND_RETRY                   │
│    │   Per-CAPTURE retry. TA stays armed (op=2, mode=3).     │
│    │   KEEP POLLING — do NOT cancel/re-arm (starves matcher) │
│    │   Count once per press for identify.                    │
│    │                                                          │
│    ├─ result == 1009: PREPROCESS_FAILED                      │
│    │   One bounded cancel+re-arm retry per press.            │
│    │   Finger-down gated, budget ~3/claim.                   │
│    │                                                          │
│    └─ result == 1006: definitive no-match                    │
│                                                              │
│    Identify: N failed presses without flip (default 5)       │
│    → report no-match                                         │
├──────────────────────────────────────────────────────────────┤
│ 5. On match (optional, stock parity):                        │
│    UPDATE_STITCH (1085): {1000@+4, 12@+8, gid@+0x60,         │
│                            fid@+0x64}                         │
│    FEATURE_STUDY (1086): {gid@+0x6c, fid@+0x70}              │
├──────────────────────────────────────────────────────────────┤
│ 6. CANCEL (1009) — clean up                                  │
│    Size 0x64, sub 8@+8                                       │
└──────────────────────────────────────────────────────────────┘
```

## Client-Side Lockout

The TA does not implement lockout (cmd 1090 is never sent). The client
must enforce it:

| Failed Attempts | Lockout |
|---|---|
| 5 | 30 seconds |
| 10 | Permanent (until reboot) |

## Warm Re-Open (Quick Resume)

When re-opening a previously booted TA (e.g., after screen off/on):

```
SCREEN_ON (1017) → SET_ACTIVE_GROUP (1014)
```

**Never** re-run the full boot cascade (109/1001) on a warm app:
- 109 (HMAC relay) fails EINVAL after a few relays
- 1001 (INIT) clears the RAM finger list

## Template Storage Layout

```
/var/lib/goodixfp/
├── hmac-key.bin                    # Fallback keymaster blob (152B)
├── fprint/
│   └── <fid8hex>.uid               # Host metadata: FP1- user_id + finger name
└── gpfs/
    └── tzstorage/data/vendor_de/0/fpdata/
        ├── finger_0_0.so           # Template slot 0 (gid=0, slot=0)
        ├── finger_0_0_bak.so       # Backup twin
        ├── finger_0_1.so           # Template slot 1
        ├── auth_token_0.so         # Per-group token binding
        ├── gf_calibration.so       # Sensor calibration data
        ├── gf_nav_base.so          # Navigation baseline
        ├── gf_fdt_base.so          # FDT baseline
        └── gf_otp_info.so          # OTP info
```

Slots: 0-4 per group (5 fingers per user, 32 total).
Naming: `finger_<gid>_<slot>.so`
Validity: first u32 LE = body_len; valid iff `body_len + 52 == file_size`.
