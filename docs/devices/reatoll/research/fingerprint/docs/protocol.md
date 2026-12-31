<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Milan Protocol Specification

The "Milan" protocol is the wire format between userspace and the goodixfp
TrustZone application. All structures are little-endian unless noted.

## Transport Header (64 bytes)

Located at shared memory offset `+0x0000`.

| Offset | Size | Field | Direction | Description |
|--------|------|-------|-----------|-------------|
| +0x00 | 4 | payload_phys | REQ | Physical address of payload buffer (kernel-patched on Gen2) |
| +0x04 | 4 | payload_len | REQ/RSP | Payload length; TA writes `0xffffffff` when refusing |
| +0x08 | 4 | seq | REQ | Sequence number (caller-incremented) |
| +0x0c | 4 | entry_type | REQ | 1=invoke, 2=user, 3=test, 4=dump |
| +0x10 | 8 | time_ms | REQ | Epoch milliseconds |
| +0x18 | 4 | log_level | REQ | Log level (0) |
| +0x1c | 4 | result | RSP | TA status code |
| +0x20 | 4 | cmd | REQ | Command ID (for entry_type==1) |
| +0x24 | 4 | payload_len2 | REQ | Echo of +0x04 |
| +0x28 | 24 | _pad | — | Padding to 64 bytes |

## Payload Frame Header (16 bytes)

Located at shared memory offset `+0x1000` (start of payload).

| Offset | Size | Field | Direction | Description |
|--------|------|-------|-----------|-------------|
| +0x00 | 1 | reset_flag | REQ | Nonzero → TA asserts SPI HW reset |
| +0x01 | 3 | _pad | — | Padding |
| +0x04 | 4 | target | REQ | 1000=fp-core domain, 1002=sensor domain |
| +0x08 | 4 | cmd | REQ | Sub-command code |
| +0x0c | 4 | result | RSP | Final gf_error (mirror of hdr+0x1c) |
| +0x10 | 4 | data_len | RSP | TA data length (NOT an exception flag) |

## Framing Rules

1. Every payload **except** the IRQ family must be padded to **≥ 0x60 bytes**.
   Smaller payloads return error 1003 (BAD_PARAMS).
2. IRQ (target=1002, cmd=5) and WAKEUP (target=1002, cmd=9) must be
   **exactly 0x40 bytes**. Padding to 0x60 **crashes the TA**.
3. irq_capture uses the same framing ({1002@+4, 5@+8}) with send size
   **0x50000** (persistent image buffer). Never cleared between polls.

## Command Table

All offsets relative to payload start (window + 0x1000).

### Entry 1 — Invoke Commands

| Cmd | Name | Size | Request Layout | Response Layout |
|-----|------|------|----------------|-----------------|
| 1000 | DETECT_SENSOR | 0x208 | zeroed | g_config 416B @ +0x60 |
| 1001 | INIT | 0x158 | fw_info@+0x60, OTP@+0x8c, otp_len@+0x14c | geometry 6×u32@+0x64, OTP writeback@+0x8c |
| 1005 | INIT_FINISHED | 0x64 | zeroed | — (rebuilds finger index) |
| 1006 | PRE_ENROLL | 0x68 | all-zero | challenge u64 @ +0x60 |
| 1007 | ENROLL | 0xb0 | gid@+0x0c, echo@+0x69, HAT[69]@+0x6a | — |
| 1008 | POST_ENROLL | 0x60 | zeroed | — |
| 1009 | CANCEL | 0x64 | sub 8@+8 | current_op u32 @ +0x60 |
| 1010 | AUTHENTICATE | 0x78 | sub 1@+8, gid@+0x60, 8B zeros@+0x68, op_id@+0x70 | — |
| 1011 | GET_AUTH_ID | 0x48 | sub 5@+8 | auth_id u64 @ +0x20 |
| 1012 | SAVE | 0x6c | 1000@+4, sub 9@+8, gid@+0x60, fid@+0x64 | echoed fid @ +0x50 |
| 1013 | REMOVE | 0xa0 | sub 6@+8, gid@+0x60, fid@+0x64 | status@+0x6c, +0x94 |
| 1014 | SET_ACTIVE_GROUP | 0x64 | sub 0@+8, gid@+0x20, path@+0x24 | — (triggers loader pass) |
| 1015 | ENUMERATE | 0xb4 | 1000@+4, sub 7@+8 | count@+0x60, fid[10]@+0x64, gid[10]@+0x8c |
| 1016 | IRQ | **0x40** | target 1002@+4, sub 5@+8 | irq_type u32 @ +0x1c |
| 1016 | IRQ capture | 0x50000 | same framing | ctx (see below) |
| 1017 | SCREEN_ON | 0x60 | zeroed | — |
| 1018 | SCREEN_OFF | 0x60 | zeroed | — |
| 1085 | UPDATE_STITCH | 0x78 | 1000@+4, 12@+8, gid@+0x60, fid@+0x64 | — |
| 1086 | FEATURE_STUDY | 0x78 | gid@+0x6c, fid@+0x70, flags@+0x74 | — |
| 1101 | ARM_KEY_MODE | 0x60 | **all-zero** (no sub-header) | — |
| 1104 | GET_OTP_DATA | 0x74 | — | OTP data |

### Entry 2 — User Commands

| Cmd | Name | Size | Layout |
|-----|------|------|--------|
| 109 | HMAC_KEY_RELAY | 0x100 | 1000@+4, 10@+8, key_len@+0x10, blob[152]@+0x14 |
| 103 | get_id_list | 0x10000 | RSP: count@+0x00, first_fid@+0x2c |

### Entry 4 — Dump Commands

| Cmd | Name | Size | Layout |
|-----|------|------|--------|
| 1079 | DUMP_TEMPLATE | 0x84000 | REQ: fid@+4; RSP: TLV PDU, size@+0x64000; 1047=not loaded |
| 1080 | DUMP_DATA | 0x84000+ | sub@+0; sub 12=state, sub 1=algo debug; **sub 5 KILLS TA** |
| 1081 | DUMP_ORIGIN | — | **NEVER CALL** (unguarded memcpy, crash) |

## IRQ Capture Context

When polling with irq_capture (cmd 1016, size 0x50000), the response
contains a context block:

| Offset | Size | Field | Description |
|--------|------|-------|-------------|
| +0x60 | 4 | irq_type | IRQ bitmask (see below) |
| +0x64 | 4 | op | Current operation code |
| +0x68 | 4 | mode | Current mode |
| +0x4fcc4 | 4 | fid | Matched/enrolled finger ID (at completion flip) |
| +0x4ff98 | 4 | done_flag | Operation done flag |
| +0x4ff9c | 4 | step | Current step (re-seed to 1 if not in {2..6}) |

### IRQ Bits

| Bit | Meaning |
|-----|---------|
| 0x0002 | FINGER_DOWN |
| 0x0004 | FINGER_UP |
| 0x0080 | IMAGE_READY |
| 0x0100 | RESET_NEEDED |
| 0x2000 | FRAME_DONE |
| 0x4000 | ESD |

### Completion Flip

Enrollment or authentication completes when **op == 52** (OP_COMPLETED).
For enrollment, additionally **mode == 2**. The finger ID is at `+0x4fcc4`.

## HAT (Hardware Auth Token) — 69 bytes

| Offset | Size | Field | Encoding |
|--------|------|-------|----------|
| 0 | 1 | version | u8 |
| 1 | 8 | challenge | u64 LE |
| 9 | 8 | user_id | u64 LE |
| 17 | 8 | authenticator_id | u64 LE |
| 25 | 4 | auth_type | u32 **BE** (keep 0) |
| 29 | 8 | timestamp | u64 **BE** |
| 37 | 32 | hmac | HMAC-SHA256 over bytes 0..36 |

## Error Codes

| Code | Name | Description |
|------|------|-------------|
| 0 | OK | Success |
| 1001 | GENERAL | General error |
| 1003 | BAD_PARAMS | Payload < 0x60 or entry_type == 0 |
| 1009 | CANCELED | Operation canceled / preprocess failed |
| 1047 | FINGER_NOT_EXIST | Finger ID not found |
| 1049 | TA_DEAD | TA refused registration (hdr+4 == 0xffffffff) |
| 1055 | HAT_VERSION | HAT version echo mismatch |
| 1056 | INVALID_CHALLENGE | Challenge validation failed |
| 1057 | UNTRUSTED_ENROLL | HMAC mismatch → retry with empty-key HMAC |
| 1062 | ALREADY_DETECTED | Second DETECT in same boot → reboot required |
| 1064 | AUTH_RETRY | Match failed, keep trying (per-capture, not per-press) |
| 1070 | UNKNOWN_CMD | Unknown command |
| 1088 | COLD_INSTANCE | Cold TA instance |

## File Service (Listener 0x0a)

Fixed message size: **0x4e48 bytes**. libdrmfs grammar.

| Op | Name | Request | Response |
|----|------|---------|----------|
| 0x202 | OPEN | path[256]@+4, flags@+0x104 | handle u32@+4 |
| 0x203 | OPENAT | dirfd@+4, path@+8, flags@+0x108 | handle@+4 |
| 0x206 | CREAT | path@+4, mode@+0x104 | handle@+4 |
| 0x207 | READ | fd@+4, count@+8 | data@+4, n@+0x4e24 |
| 0x208 | WRITE | fd@+4, data@+8, n@+0x4e28 | written@+4 |
| 0x209 | CLOSE | fd@+4 | 0@+4 |
| 0x20a | LSEEK | fd@+4, off@+8, whence@+0xc | off@+4 |
| 0x20c | UNLINK | path@+4 | 0/-1@+4 |
| 0x20e | FSTAT | fd@+4 | stat[0x68]@+4 |
| 0x214 | RENAME | old@+4, new@+0x108, ... | 0/-1@+4 |
| 0x216 | FSYNC | fd@+4 | 0@+4 |
| 0x219 | MKDIR | path@+4, mode@+0x104 | 0/-1@+4 |
| 0x21c | ERRNO | — | errno@+4 |

Handles start at 0x100. Errors: 8-byte reply {pad, i32 -1}.

## GPFS Sealed Store (Listener 0x7000)

| Offset | Size | Field |
|--------|------|-------|
| +0 | 4 | op (op%4: 0=read, 1=write, 2=delete, 3=rename; op/4: 0=auto, 1=data, 2=persist) |
| +4 | 256 | name |
| +260 | 4 | offset / newname |
| +264 | 4 | len |
| +268 | 4 | backup flag |
| +272 | ... | data |

Response: op echo@+0, errno@+4, count@+8, data@+12.

## Template File Format

Files: `finger_<gid>_<slot>.so` under `gpfs/tzstorage/data/vendor_de/0/fpdata/`

Validity invariant: first u32 LE = body_len X; valid iff `X > 0 && X + 52 == file_size && size > 52`.

Observed sizes: finger template 0x1a718 (108312 B), auth_token 0x46, gf_calibration 0x5ab4.
