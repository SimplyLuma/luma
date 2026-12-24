/*
 * gf_crypto.c — Cryptographic operations in the Goodix fingerprint TA
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * Address mapping: Ghidra VA = raw VA + 0x10000
 *   gf_aes_encrypt @ raw 0x6714c (Ghidra 0x7714c)
 *   gf_aes_decrypt @ raw 0x67172 (Ghidra 0x77172)
 *
 * NOTE: The functions named gf_aes_encrypt/gf_aes_decrypt in the binary
 * do NOT appear to perform AES operations. Disassembly shows they are
 * simple wrapper stubs that call an internal memory-copy function
 * (ta_internal_memcpy @ 0x6c7ce). The actual AES operations likely
 * happen inside QSEE (qsee_cipher_*) or in the obfuscated algorithm
 * functions (names like _4y32KT7z5cCh, b0vk3g6X8RjMs, etc.).
 */

#include "goodix_ta_types.h"
#include "goodix_ta_qsee.h"

/* Internal TA memcpy-like helper @ 0x6c7ce */
extern void *ta_internal_memcpy(void *dst, const void *src, u32 n);

/*
 * gf_aes_encrypt @ 0x6714c — 38 bytes, 16 instructions
 *
 * Disassembly:
 *   0x6714c: push {r7, lr}
 *   0x6714e: mov  r7, sp
 *   0x67150: mov  ip, r0          ; ip = param_1 (key/context?)
 *   0x67152: movw r0, #0x3f2      ; r0 = 0x3f2 (GF_ERROR_INVALID = 1010)
 *   0x67156: cmp.w ip, #0
 *   0x6715a: it   eq
 *   0x6715c: popeq {r7, pc}       ; if param_1 == NULL, return 0x3f2
 *   0x6715e: cmp  r1, #0          ; param_2
 *   0x67160: it   ne
 *   0x67162: cmpne r3, #0         ; param_4
 *   0x67164: beq  #0x67170        ; if param_2 == NULL or param_4 == NULL, return 0x3f2
 *   0x67166: mov  r0, r1          ; dst = param_2
 *   0x67168: mov  r1, ip          ; src = param_1
 *   0x6716a: bl   #0x6c7ce        ; ta_internal_memcpy(param_2, param_1, ???)
 *   0x6716e: movs r0, #0          ; return 0 (success)
 *   0x67170: pop  {r7, pc}
 *
 * Despite the name, this function copies data from param_1 to param_2
 * (via ta_internal_memcpy @ 0x6c7ce) when all parameters are non-NULL.
 * The third argument (r2, passed through to the memcpy) is the length.
 * The actual AES encryption is NOT performed here — this appears to be
 * a data-movement wrapper, possibly for key material or a misnamed stub.
 *
 * Returns: 0 on success, 0x3f2 (1010) on invalid parameters.
 */
u32 gf_aes_encrypt(void *param_1, void *param_2, u32 param_3, void *param_4)
{
    if (param_1 == NULL)
        return GF_ERROR_INVALID;  /* 0x3f2 */
    if (param_2 != NULL && param_4 != NULL) {
        ta_internal_memcpy(param_2, param_1, param_3);
        return GF_OK;
    }
    return GF_ERROR_INVALID;
}

/*
 * gf_aes_decrypt @ 0x67172 — 38 bytes, 16 instructions
 *
 * Identical structure to gf_aes_encrypt (same byte count, same pattern).
 * The two functions are separate symbols but have the same code shape.
 * Disassembly at 0x67172 mirrors 0x6714c exactly.
 *
 * Like gf_aes_encrypt, this is a data-movement wrapper, not an AES
 * decryption routine. The actual decryption likely happens in QSEE
 * or in the obfuscated algorithm functions.
 */
u32 gf_aes_decrypt(void *param_1, void *param_2, u32 param_3, void *param_4)
{
    if (param_1 == NULL)
        return GF_ERROR_INVALID;
    if (param_2 != NULL && param_4 != NULL) {
        ta_internal_memcpy(param_2, param_1, param_3);
        return GF_OK;
    }
    return GF_ERROR_INVALID;
}

/*
 * ---------------------------------------------------------------------------
 * HMAC key management (gf_set_hmac_key @ 0x665b0, gf_get_hmac_key @ 0x662c4)
 * ---------------------------------------------------------------------------
 * These functions are larger (1060 and 372 bytes respectively) and involve
 * QSEE HMAC operations. The Ghidra decompilation shows only error-path stubs
 * (gf_ta_sprintf calls), indicating the main logic uses indirect calls that
 * Ghidra could not resolve. Full reconstruction requires deeper analysis
 * of the disassembly at raw 0x665b0 and 0x662c4.
 *
 * gf_generate_hmac_enroll @ 0x66c20 (364 bytes)
 * gf_generate_hmac_authenticate @ 0x66f4c (512 bytes)
 *   — These generate HMACs for enroll/authenticate operations.
 *   — Ghidra shows only error stubs; full logic uses QSEE HMAC syscall.
 *
 * Status: NOT YET RECONSTRUCTED — requires detailed disassembly analysis.
 */
