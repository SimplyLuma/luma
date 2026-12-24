# Blob Audit — reatoll (Realme 6 Pro, SM7125)

Last updated: 2026-12-24 (v22 boot image)

## Summary

| Category | Count | Notes |
|----------|-------|-------|
| Built from reviewable source | 10 components | Kernel, DTB, initramfs, GPU GMU/SQE, regulatory.db, 3× WCN3990 data files, camera stack |
| PAS-locked proprietary | 8 components | Hardware constraint — TrustZone/eFuses verify Qualcomm signatures |
| PAS-locked with reviewable docs | 8/8 | Full documentation exists for all PAS-locked components |

## From Reviewable Source (loaded on device)

| Component | Source | Verification |
|-----------|--------|--------------|
| Kernel 7.2.15-luma1-reatoll+ | clang 23.1.7, native-rebuild tree | `uname -r` |
| 806 kernel modules | Same build tree as kernel | vermagic match |
| DTB | DTS recompiled (with camera fixes) | md5 3b714dfd... |
| Initramfs | busybox 1.36.1 (`-fno-pie -no-pie`) + clean-room init | 24MB cpio.gz |
| GPU GMU (a630_gmu.bin) | `gmu_generate_r2.py` | Byte-exact |
| GPU SQE (a630_sqe.fw) | `qrisc_asm.py` | Byte-exact |
| regulatory.db | wireless-regdb + db2fw.py | From source |
| WCN3990 firmware-5.bin | `gen_firmware_5.py` | Byte-identical (60 B) |
| WCN3990 crnv21.bin | `gen_crnv21.py` + 44-tag data | Byte-identical (4,587 B) |
| WCN3990 board-2.bin | `gen_board2.py` + extracted JSON | Byte-identical (893,528 B) |
| Camera stack | CAMSS driver + libcamera simple pipeline + IPA YAMLs | 6/6 cameras, frame captured |
| Fingerprint userspace | goodix_fp_tee.c + daemon + libfprint driver | Device node present |

## PAS-Locked Proprietary (loaded on device, hardware constraint)

These cannot be replaced with custom builds. TrustZone (QSEE) or the
peripheral's own mask ROM verifies cryptographic signatures against
keys fused in hardware eFuses. This is not bypassable on production
devices — Fairphone 6 and the Luma FP6 port use the same approach.

| Blob | Size | Verifier | Reviewable documentation |
|------|------|----------|--------------------------|
| modem.mbn | ~59MB | Modem PBL/MBA (separate eFuses) | `docs/research/modem/` |
| adsp.mbn | ~16MB | TrustZone PAS ID 1 | `docs/research/adsp-cdsp/` |
| cdsp.mbn | ~3.2MB | TrustZone PAS ID 18 | `docs/research/adsp-cdsp/` |
| a615_zap.mbn | ~2KB | TrustZone PAS (GPU secure mode) | `docs/research/` (a615-zap-work) |
| wlanmdsp.mbn | 3.7MB | TrustZone PAS ID 6 (WCNSS) | `docs/research/wcn3990/` |
| crbtfw21.tlv | 177KB | WCN3990 ROM RSA-2048 | `docs/research/wcn3990/bt-patch/` |
| goodixfp.b00-b07 | varies | TrustZone TA loader | `docs/research/goodix-ta/` |
| Novatek NT36672C | varies | Proprietary MCU (not PAS) | `docs/research/novatek/` (35.4% coverage) |

## PAS ID Reference (SM7125)

| Subsystem | PAS ID | Firmware |
|-----------|--------|----------|
| Modem | 4 (MBA/PBL path) | modem.mbn |
| ADSP | 1 | adsp.mbn |
| CDSP | 18 | cdsp.mbn |
| SLPI | 12 | slpi.mdt |
| WCNSS (WLAN/BT) | 6 | wlanmdsp.mbn |
| NPU | 23 | npu.mdt |
| Venus | 9 | venus.mdt |
