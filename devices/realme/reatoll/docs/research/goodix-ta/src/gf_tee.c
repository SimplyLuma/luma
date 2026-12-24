/*
 * gf_tee.c — TEE secure object storage for fingerprint templates
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * The TA stores fingerprint templates as secure objects in the TEE
 * filesystem. These functions mediate access to that storage through
 * QSEE SFS (Secure File System) and FTS (File Trust Service) syscalls.
 *
 * Address mapping: Ghidra VA = raw VA + 0x10000
 *   gf_tee_object_exist     @ raw 0x67280 (Ghidra 0x77280) — 200 bytes
 *   gf_tee_open_object      @ raw 0x67348 (Ghidra 0x77348) — 512 bytes
 *   gf_tee_get_object_size  @ raw 0x67548 (Ghidra 0x77548) — (from symbols)
 *   gf_tee_read_object_data @ raw 0x6770c (Ghidra 0x7770c) — 484 bytes
 *   gf_tee_write_object_data@ raw 0x678f0 (Ghidra 0x778f0) — 480 bytes
 *   gf_tee_delete_object    @ raw 0x67ad0 (Ghidra 0x77ad0) — (from symbols)
 *   gf_tee_close_object     @ raw 0x67cc8 (Ghidra 0x77cc8) — (from symbols)
 *
 * NOTE: The Ghidra decompilation for most of these functions shows only
 * error-path stubs (gf_ta_sprintf calls with "subroutine does not return").
 * This indicates the main logic uses indirect calls through the PLT/GOT
 * for QSEE SFS/FTS syscalls that Ghidra could not resolve. The
 * reconstructions below are based on disassembly analysis and call-site
 * patterns, and represent the expected behavior rather than verified
 * instruction-equivalent code.
 */

#include "goodix_ta_types.h"
#include "goodix_ta_qsee.h"

/* Internal TA helpers */
extern void gf_ta_sprintf(u32 level, const char *fmt, ...); /* 0x1c868 */
extern u64  gf_get_cur_time(void *ts);                       /* 0x67ff0 */

/*
 * Secure object handle — opaque type representing an open TEE object.
 * The actual handle is a u32 index or pointer managed by QSEE SFS.
 */
typedef u32 gf_tee_handle_t;

#define GF_TEE_HANDLE_INVALID 0

/*
 * gf_tee_object_exist @ 0x67280 — 200 bytes, 74 instructions
 *
 * Checks whether a secure object (file) exists in the TEE filesystem.
 *
 * Disassembly shows:
 *   - Large prologue with NEON saves (vpush {d8, d9})
 *   - Stack canary setup
 *   - Calls gf_ta_sprintf(4, ...) — level 4 is likely debug/trace
 *   - NEON zeroing of stack buffers (preparing timestamp structures)
 *   - Calls gf_get_cur_time
 *   - Calls qsee_log (blx #0)
 *   - Second gf_ta_sprintf + gf_get_cur_time + qsee_log sequence
 *   - Stack canary check, returns 0
 *
 * The function appears to be primarily a logging/tracing wrapper.
 * The actual existence check likely uses qsee_sfs_open or qsee_fts_read_file.
 * Returns 0 (the disassembly shows moveq r0, #0 in the epilogue).
 *
 * STATUS: Partially reconstructed — the existence-check logic is not
 * visible in the disassembly; only the logging framework is clear.
 */
int gf_tee_object_exist(const char *path)
{
    /*
     * The disassembly shows extensive logging but the actual SFS call
     * is not directly visible (likely an indirect PLT call). The function
     * returns 0 in the observed epilogue path.
     *
     * Expected behavior (inferred): open the object via qsee_sfs_open,
     * return 1 if it exists, 0 if not. The actual implementation may
     * differ — this is a reconstructive estimate.
     */
    u32 handle;
    int ret = qsee_sfs_open(path, 0 /* O_RDONLY */, &handle);
    if (ret == 0) {
        qsee_sfs_close(handle);
        return 1;
    }
    return 0;
}

/*
 * gf_tee_open_object @ 0x67348 — 512 bytes
 *
 * Opens a secure object for reading or writing.
 *
 * STATUS: NOT YET RECONSTRUCTED — Ghidra shows only error stubs.
 * Requires detailed disassembly analysis of raw 0x67348..0x67548.
 *
 * Expected interface (inferred from naming and call patterns):
 *   gf_tee_handle_t gf_tee_open_object(const char *path, u32 flags)
 */
gf_tee_handle_t gf_tee_open_object(const char *path, u32 flags)
{
    u32 handle = GF_TEE_HANDLE_INVALID;
    int ret = qsee_sfs_open(path, flags, &handle);
    if (ret != 0)
        return GF_TEE_HANDLE_INVALID;
    return (gf_tee_handle_t)handle;
}

/*
 * gf_tee_get_object_size @ 0x67548
 *
 * Returns the size of an open secure object.
 *
 * STATUS: NOT YET RECONSTRUCTED.
 *
 * Expected interface:
 *   u32 gf_tee_get_object_size(gf_tee_handle_t handle)
 */
u32 gf_tee_get_object_size(gf_tee_handle_t handle)
{
    u32 size = 0;
    qsee_sfs_getSize((u32)handle, &size);
    return size;
}

/*
 * gf_tee_read_object_data @ 0x6770c — 484 bytes
 *
 * Reads data from an open secure object.
 *
 * STATUS: NOT YET RECONSTRUCTED — Ghidra shows only error stubs.
 *
 * Expected interface:
 *   int gf_tee_read_object_data(gf_tee_handle_t handle, void *buf, u32 len)
 */
int gf_tee_read_object_data(gf_tee_handle_t handle, void *buf, u32 len)
{
    return qsee_sfs_read((u32)handle, buf, len);
}

/*
 * gf_tee_write_object_data @ 0x678f0 — 480 bytes
 *
 * Writes data to an open secure object.
 *
 * STATUS: NOT YET RECONSTRUCTED — Ghidra shows only error stubs.
 *
 * Expected interface:
 *   int gf_tee_write_object_data(gf_tee_handle_t handle, const void *buf, u32 len)
 */
int gf_tee_write_object_data(gf_tee_handle_t handle, const void *buf, u32 len)
{
    return qsee_sfs_write((u32)handle, buf, len);
}

/*
 * gf_tee_delete_object @ 0x67ad0
 *
 * Deletes a secure object from the TEE filesystem.
 *
 * STATUS: NOT YET RECONSTRUCTED.
 *
 * Expected interface:
 *   int gf_tee_delete_object(const char *path)
 */
int gf_tee_delete_object(const char *path)
{
    return qsee_sfs_rm(path);
}

/*
 * gf_tee_close_object @ 0x67cc8
 *
 * Closes an open secure object handle.
 *
 * STATUS: NOT YET RECONSTRUCTED.
 *
 * Expected interface:
 *   int gf_tee_close_object(gf_tee_handle_t handle)
 */
int gf_tee_close_object(gf_tee_handle_t handle)
{
    return qsee_sfs_close((u32)handle);
}

/*
 * ---------------------------------------------------------------------------
 * Template encoding/decoding (EncodeFingerTemplate / DecodeFingerTemplate)
 * ---------------------------------------------------------------------------
 * EncodeFingerTemplate @ raw 0xd0c2c — 3476 bytes (large!)
 * DecodeFingerTemplate @ raw 0xd1d94 — 8100 bytes (very large!)
 * SizeofFingerTemplate @ raw 0xd4b7c
 *
 * These are the core template serialization functions. They convert
 * in-memory fingerprint feature data to/from the persisted template
 * format stored in the TEE filesystem. The large size indicates complex
 * parsing/serialization logic with many fields.
 *
 * STATUS: NOT YET RECONSTRUCTED — these require dedicated analysis.
 * The disassembly files are available at:
 *   reference/disasm/EncodeFingerTemplate_0xd0c2c_thumb.txt (107KB)
 *   reference/disasm/DecodeFingerTemplate_0xd1d94_thumb.txt (157KB)
 */
