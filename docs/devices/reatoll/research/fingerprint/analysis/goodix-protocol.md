<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Goodix GF3626 TA (goodixfp) — Protocol & Implementation Analysis

Target: Realme 6 Pro / RMX2061 (SM7125 "Nura"), mainline Linux 7.3.3-sm7125
TA: goodixfp (QSEE secure app; firmware goodixfp.mdt + .bNN in /lib/firmware/qcom/sm7125/reatoll/)
Protocol family: "Milan" (TA-internal gf_milan_*; stock HAL = libgf_hal_G3.so)

## Source authority map (read first)

| # | Source | Status |
|---|--------|--------|
| 1 | route2-stack/ (gfproto.py, fpclient.py, flows.py, fpsupplicant.py, capture-v15.py, capture-v16-auth.py) | LIVE-PROVEN on device (R2 enroll, R3 auth). Authoritative for wire formats. |
| 2 | r4-libfprint/.../drivers/goodixqsee/ (transport, supplicant, driver .c/.h) | C port of (1), live-proven M1-M4. Authoritative for Gen2 TEE transport. |
| 3 | Kernel: goodix_fp_tee.c, qcom_qseecom_ta.c, uapi qcom_qseecom_ta.h, uapi tee.h | Authoritative for kernel ABIs. |
| 4 | FINGERPRINT-R2-ENROLLMENT.md, R3-AUTH.md, R4-DRIVER.md | Live-run evidence + TA disassembly notes. |
| 5 | src/goodixfpd/ (gf_ta_proto.h, goodixfpd.c, goodixfpctl.c), FINGERPRINT_IMPLEMENTATION.md | EARLY GUESS-BASED skeleton. Many layouts WRONG — see section 10. |

## 1. QSEECom transport layer

### 1.1 Gen2 — /dev/tee0 (client) + /dev/teepriv0 (privileged)

Ioctl words (magic 0xa4; size field is part of the word):
- TEE_IOC_VERSION = _IOR(0xa4, 0, tee_ioctl_version_data) — 12 B
- TEE_IOC_SHM_ALLOC = _IOWR(0xa4, 1, tee_ioctl_shm_alloc_data) — 16 B; RETURN = shm fd, id @ arg+12
- TEE_IOC_OPEN_SESSION = _IOR(0xa4, 2, tee_ioctl_buf_data)
- TEE_IOC_INVOKE = _IOR(0xa4, 3, tee_ioctl_buf_data)
- TEE_IOC_CLOSE_SESSION = _IOR(0xa4, 5, tee_ioctl_close_session_arg) — bare u32
- TEE_IOC_SUPPL_RECV = _IOR(0xa4, 6, tee_ioctl_buf_data)
- TEE_IOC_SUPPL_SEND = _IOR(0xa4, 7, tee_ioctl_buf_data)

VERSION must report impl_id == 5 (TEE_IMPL_ID_QSEECOM).

Bring-up sequence:
1. open("/dev/tee0") -> fd_c; open("/dev/teepriv0") -> fd_p
2. ioctl(fd_c, TEE_IOC_VERSION) -> assert impl_id==5
3. shm_win = SHM_ALLOC(fd_c, WINDOW); mmap
4. shm_name_p = SHM_ALLOC(fd_p, 64); "goodixfp\0"
5. shm_name_c = SHM_ALLOC(fd_c, 64); "goodixfp\0"
6. load_session = OPEN_SESSION(fd_p, uuid=0, num_params=1, p0=MEMREF_INPUT{a=0,b=9,c=shm_name_p})
7. session = OPEN_SESSION(fd_c, uuid=0, num_params=1, p0=MEMREF_INPUT{a=0,b=9,c=shm_name_c})

Window layout: +0x0000 64B req header; +0x0040 64B rsp header; +0x1000 payload

Per-command sequence:
- stage: win[0:64]=milan_hdr(len=n, seq=++seq, entry, ts_ms, cmd_id, len2=n); win[0x1000:]=payload
- invoke arg = {func=0, session, num_params=4, params={MEMREF_INPUT{0,64,shm}, MEMREF_OUTPUT{0x40,64,shm}, VALUE_INPUT{0,4,0}, MEMREF_INOUT{0x1000,n,shm}}}
- ioctl(fd_c, TEE_IOC_INVOKE)
- fold: memcpy(win[0:64], win[0x40:0x80], 64)
- status = u32 @ win+0x1c; refused = (u32 @ win+4 == 0xffffffff); result = u32 @ payload+0x0c

### 1.2 Gen1 — /dev/qseecom_ta (custom qcom_qseecom_ta.c)

Ioctls (magic 'Q'): LOOKUP, START, SEND, SHUTDOWN, WINDOW, LISTENER_REGISTER/UNREGISTER/WAIT/RESPOND
Window: +0x0000 hdr (64B); +0x0800 SGL; +0x1000 payload
Critical: client patches payload PHYS into hdr+0x00; SGL size = (n+0x2fff)&~0xfff

## 2. Milan protocol

### 2.1 Transport header — 64 B @ window+0x0
+0x00 u32 payload_phys; +0x04 u32 len; +0x08 u32 seq; +0x0c u32 entry_type (1=invoke 2=user 3=test 4=dump); +0x10 u64 time_ms; +0x18 u32 log_level; +0x1c u32 result (RSP); +0x20 u32 cmd; +0x24 u32 payload_len2

### 2.2 Payload frame header — 16 B @ window+0x1000
+0x00 u8 reset_flag; +0x04 u32 target (1000=fp-core, 1002=sensor); +0x08 u32 cmd (sub-command); +0x0c u32 result (RSP); +0x10 u32 data_len (RSP)

Framing rules:
- Every payload EXCEPT IRQ family padded to >= 0x60
- IRQ (target 1002 cmd 5) and WAKEUP (target 1002 cmd 9) must be EXACTLY 0x40 bytes
- irq_capture: send size 0x50000 (persistent image buffer), NEVER cleared between polls

### 2.3 Command table (offsets relative to payload start)

| Cmd | Name | Entry | Size | Layout |
|-----|------|-------|------|--------|
| 1000 | DETECT_SENSOR | 1 | 0x208 | RSP: 416B g_config @+0x60 |
| 1001 | INIT | 1 | 0x158 | REQ fw_info@+0x60, OTP@+0x8c, otp_len@+0x14c |
| 1005 | INIT_FINISHED | 1 | 0x64 | rebuilds finger index hash table |
| 1006 | PRE_ENROLL | 1 | 0x68 | RSP challenge u64 @+0x60 |
| 1007 | ENROLL | 1 | 0xb0 | gid@+0x0c; version echo@+0x69; HAT 69B@+0x6a |
| 1008 | POST_ENROLL | 1 | 0x60 | only AFTER successful SAVE |
| 1009 | CANCEL | 1 | 0x64 | sub 8@+8; RSP current op@+0x60 |
| 1010 | AUTHENTICATE | 1 | 0x78 | sub 1@+8; gid@+0x60; 8B zeros@+0x68; op_id@+0x70 |
| 1011 | GET_AUTH_ID | 1 | 0x48 | sub 5@+8; RSP auth_id u64@+0x20 |
| 1012 | SAVE | 1 | 0x6c | 1000@+4, sub 9@+8, gid@+0x60, fid@+0x64; RSP fid@+0x50 |
| 1013 | REMOVE | 1 | 0xa0 | sub 6@+8; gid@+0x60, fid@+0x64; fid==0 purges group |
| 1014 | SET_ACTIVE_GROUP | 1 | 0x64 | sub 0@+8; gid@+0x20, path@+0x24; triggers loader pass |
| 1015 | ENUMERATE | 1 | 0xb4 | 1000@+4, sub 7@+8; RSP count@+0x60, fid[]@+0x64, gid[]@+0x8c |
| 1016 | IRQ | 1 | 0x40 EXACT | target 1002@+4, sub 5@+8; RSP irq_type@+0x1c |
| 1016 | IRQ capture | 1 | 0x50000 | ctx: irq_type@+0x60, op@+0x64, mode@+0x68, step@+0x4ff9c, fid@+0x4fcc4 |
| 1017/1018 | SCREEN_ON/OFF | 1 | 0x60 | zeroed |
| 1079 | DUMP_TEMPLATE | 4 | 0x84000 | REQ fid@+4; RSP TLV PDU; 1047 = not loaded |
| 1085 | UPDATE_STITCH | 1 | 0x78 | 1000@+4, 12@+8, gid@+0x60, fid@+0x64 |
| 1086 | FEATURE_STUDY | 1 | 0x78 | gid@+0x6c, fid@+0x70 |
| 1101 | ARM_KEY_MODE | 1 | 0x60 | ALL-ZERO payload, arms touch window |
| 1104 | gf_hw_get_otp_data | 1 | 0x74 | stock boot cascade |
| 109 | HMAC_KEY_RELAY | 2 | 0x100 | 1000@+4, 10@+8, key_len@+0x10, blob@+0x14 (152B) |
| 103 | get_id_list | 2 | 0x10000 | RSP count@+0x00, first fid@+0x2c |

### 2.4 Error codes
0 OK; 1001 GENERAL; 1003 BAD_PARAMS; 1009 CANCELED/PREPROCESS_FAILED; 1047 FINGER_NOT_EXIST; 1049 TA_DEAD; 1055 HAT version mismatch; 1056 INVALID_CHALLENGE; 1057 UNTRUSTED_ENROLL; 1062 already-DETECTed; 1064 AUTH_FAIL_RETRY; 1070 UNKNOWN_CMD; 1088 cold-instance

IRQ bits: 0x2 DOWN, 0x4 UP, 0x80 IMAGE, 0x100 RESET, 0x2000 FRAME_DONE, 0x4000 ESD

## 3. Enrollment flow (live-proven R2)

Sensor bring-up: ENABLE_POWER -> RESET -> 20ms -> ENABLE_SPI_CLK -> ~500ms
Supplicant started BEFORE TA boot
TA load (privileged + client OPEN_SESSION)

Stock boot cascade:
1. HMAC relay cmd 109 entry-2 {1000@+4,10@+8,key_len@+0x10,blob@+0x14} size 0x100
2. DETECT 1000 (0x208) [1062 => REBOOT]
3. INIT 1001 (0x158)
4. cmd 1104 (0x74)
5. INIT_FINISHED 1005 (0x64)
6. SCREEN_ON 1017
7. irq_capture 1016 x2
8. SET_ACTIVE_GROUP 1014 (gid 0)

Enrollment:
9. SET_ACTIVE_GROUP(gid,path) 1014
10. PRE_ENROLL 1006 -> nonce u64 @ rsp+0x60
11. build HAT (69B): version@0, challenge LE@1..8, user_id LE@9..16, auth_id LE@17..24, auth_type BE@25..28, timestamp BE@29..36, HMAC@37..68
12. ENROLL 1007 (0xb0): gid@+0xc, echo@+0x69=hat[0], HAT@+0x6a
13. IRQ pump ~120ms; mirror rsp into persistent buffer
14. COMPLETION FLIP: op==52 && mode==2 -> fid = u32 LE @ flip payload +0x4fcc4
15. SAVE 1012 (0x6c): {0@0,1000@+4,9@+8,gid@+0x60,fid@+0x64}
16. POST_ENROLL 1008 (0x60)
17. ENUMERATE 1015 to verify

## 4. Authentication flow (live-proven R3)

1. SET_ACTIVE_GROUP(gid) 1014 — only when slot table empty
2. baseline irq_capture poll
3. AUTHENTICATE 1010 (0x78): {0@0, sub 1@+8, gid@+0x60, 8B@+0x68, op_id@+0x70}
4. IRQ pump (~120ms):
   - op==52 => matched fid = u32 @ +0x4fcc4
   - code 1064 => MATCH_FAIL_AND_RETRY: keep polling, do NOT cancel/re-arm
   - code 1009 => PREPROCESS_FAILED: one bounded cancel+re-arm retry per press
   - identify: N failed presses w/o flip (default 5) => report no-match
5. on match: UPDATE_STITCH 1085, FEATURE_STUDY 1086 (optional)
6. cancel: 1009 (0x64)

## 5. File service / supplicant

### 5.1 Supplicant transport (Gen2)
Registration per listener: SHM_ALLOC(fd_priv,size); OPEN_SESSION(fd_priv, uuid=0, num_params=2, p0=VALUE_INPUT{a=listener_id}, p1=MEMREF_INOUT{0,size,shm_id})
Loop: zero shm BEFORE RECV; SUPPL_RECV (blocking); dispatch; write reply; SUPPL_SEND{ret, num_params=1, params[0]=VALUE_OUTPUT{a=req_gen}}

### 5.2 Listener 0x0a — QSEE file service (libdrmfs), fixed 0x4e48 B
0x202 OPEN path[256]@+4, flags@+0x104 -> handle@+4
0x207 READ fd@+4, count@+8 -> data@+4, n@+0x4e24
0x208 WRITE fd@+4, data@+8, n@+0x4e28 -> written@+4
0x209 CLOSE fd@+4
0x20a LSEEK fd@+4, off@+8, whence@+0xc
0x20c UNLINK path@+4
0x20e FSTAT fd@+4 -> stat@+4 (0x68B Android arm64 struct stat)
0x214 RENAME, 0x216 FSYNC, 0x219 MKDIR, 0x21c ERRNO

### 5.3 Listener 0x7000 — GPFS sealed-object store
req: u32 op@+0, name[256]@+4, s32 offset@+260, u32 len@+264, u32 backup@+268, data@+272
rsp: op echo@+0, s32 errno@+4, u32 count@+8, data@+12
op%4: 0=read 1=write 2=delete 3=rename; op/4: 0=auto 1=data 2=persist

### 5.4 Path mapping (map_path v3.1 — single namespace, CRITICAL)
/data/vendor_de/0/fpdata/<x> -> /var/lib/goodixfp/gpfs/tzstorage/data/vendor_de/0/fpdata/<x>
/data/vendor/fingerprint/<x> -> /var/lib/goodixfp/gpfs/tzstorage/data/vendor/fingerprint/<x>
/persist/<x> -> /var/lib/goodixfp-persist/<x>

## 6. Template storage format
/var/lib/goodixfp/
├── hmac-key.bin
├── fprint/<fid8hex>.uid
└── gpfs/tzstorage/data/vendor_de/0/fpdata/
    ├── finger_0_0.so (0x1a718 = 108312 B)
    ├── finger_0_0_bak.so
    ├── auth_token_0.so (0x46)
    ├── gf_calibration.so (0x5ab4), gf_nav_base.so, gf_fdt_base.so, gf_otp_info.so

Naming: finger_<gid>_<slot>.so, slots 0-4/group
Validity: first u32 LE = body len X; valid iff X>0 && X+52 == file_size && size > 52

## 7. Kernel driver interface

### /dev/goodix_fp (goodix_fp_tee.c; misc, mode 0600; DT "goodix,gf3626")
GF_IOC_RESET _IO('g',2); GF_IOC_ENABLE_IRQ _IO('g',3); GF_IOC_DISABLE_IRQ _IO('g',4)
GF_IOC_ENABLE_SPI_CLK _IOW('g',5,u32); GF_IOC_ENABLE_POWER _IO('g',7); GF_IOC_DISABLE_POWER _IO('g',8)
read() blocks until new IRQ, returns u32 count; poll() -> EPOLLIN on change
Netlink protocol 25: pushes u32 event 1 per IRQ
Bring-up: ENABLE_POWER -> RESET -> 20ms -> ENABLE_SPI_CLK -> ~500ms

## 8. Key data structures
- Milan transport header: 64B
- Payload frame header: 16B
- HAT / hw_auth_token_t — 69B: version@0, challenge LE@1, user_id LE@9, auth_id LE@17, auth_type BE@25, timestamp BE@29, hmac[32]@37
- IRQ capture context: irq_type@0x60, op@0x64, mode@0x68, done_flag@0x4ff98, step@0x4ff9c, fid@0x4fcc4, OP_COMPLETED=52
- Keymaster 0x205: req {u32 0x205, u32 auth_type=2}; rsp {i32 status, u32 key_off=12, u32 key_len=152}

## 9. TA-internal state facts
- 1014 SET_ACTIVE_GROUP is the ONLY unconditional loader call site; memsets slot table, frees RAM finger list. Policy: 1014 only when modelled table is empty.
- 1012 SAVE slot from in-RAM table; all-zero table makes finger #2 clobber slot 0. Fail-closed save guard needed.
- 1013 REMOVE deletes files only on RAM-table hit; on dead table returns success with ZERO deletes (ghost).
- One TA instance per process/boot; second DETECT/INIT -> 1062.
- 1064 is per-capture, not per-press: cancel/re-arm on first 1064 starves the pipeline.

## 10. Discrepancies in src/goodixfpd/ — DO NOT PROPAGATE

| Item | gf_ta_proto.h (guess) | Live-proven |
|------|----------------------|-------------|
| ENROLL | hat_len@+0x1c, HAT@+0x21 | gid@+0x0c, echo@+0x69, HAT@+0x6a, size 0xb0 |
| SAVE | fid@+0x1c, size 0x44 | gid@+0x60, fid@+0x64, size 0x6c |
| REMOVE | fid@+0x1c, gid@+0x20 | gid@+0x60, fid@+0x64, size 0xa0 |
| AUTHENTICATE | gid@+0x1c, op_id u64@+0x20, size 0x48 | gid@+0x60, op_id u32@+0x70, size 0x78 |
| PRE_ENROLL challenge | @+0x20 | @+0x60 |
| SET_ACTIVE_GROUP | gid@+0x1c, size 0x140 | size 0x64; gid@+0x20 |
| File service | listener 0xb, ops 1-9 | listener 0xa, ops 0x202-0x21c + listener 0x7000 GPFS |
| SGL size | (n+0xfff)&~0xfff | (n+0x2fff)&~0xfff |
| Transport | /dev/qseecom_ta only | Gen2 /dev/tee0+/dev/teepriv0 proven |
| Boot order | SAG->DETECT->INIT->INIT_FINISHED | 109->1000->1001->1104->1005->1017->2x1016->1014 |
| IRQ bits | 1<<0..4 | 0x2 down, 0x4 up, 0x80 image, 0x100 reset |
| IRQ frame | padded 0x60 | EXACTLY 0x40 |
| HMAC key set | entry-2 cmd_id 0 | entry-2 cmd 109 {1000@+4,10@+8,len@+0x10,blob@+0x14} |
