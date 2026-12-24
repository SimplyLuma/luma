/*
 * gf_hmac.c — HMAC key management reconstruction
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * ---------------------------------------------------------------------------
 * FUNCTION INVENTORY (from symbol table)
 * ---------------------------------------------------------------------------
 *
 *   gf_set_hmac_key              @ 0x665b0   1060 bytes  Internal key injection
 *   gf_get_hmac_key              @ 0x662c4    372 bytes  Internal key retrieval
 *   gf_ta_set_hmac_key           @ 0x17bfc    368 bytes  TA entry: set key
 *   gf_ta_get_hmac_key           @ 0x17d6c    352 bytes  TA entry: get key
 *   gf_generate_hmac_enroll      @ 0x66c20    364 bytes  Enroll HMAC generation
 *   gf_generate_hmac_authenticate@ 0x66f4c    512 bytes  Auth HMAC generation
 *   gf_generate_random           @ 0x66150    372 bytes  Random byte generation
 *   gf_broken_check_on_key_operation @ 0x26e64  4 bytes  Key operation guard
 *   key_table                    @ 0x1811dc    56 bytes  Key storage table
 *   gf_strkey                    @ 0x63894    116 bytes  Key-to-string (logging)
 *   sec_generate_random          @ 0x81dc8    192 bytes  Secure random (internal)
 *   sec_rsa_pri_decrypt          @ 0x81b18    688 bytes  RSA private decrypt
 *   sec_rsa_pub_encrypt          @ 0x81790    664 bytes  RSA public encrypt
 *   free_key                     @ 0x81784     12 bytes  Key buffer free
 *   COEMUnwrapKeys_open          @ 0x6b068     20 bytes  Key unwrap open
 *   ta_cryptoSelfTest            @ 0x16d040     1 byte   Crypto self-test flag
 *   gf_fido_generate_random_data @ 0x65208      4 bytes  FIDO random (stub)
 *   gf_fido_get_attestation_private_key @ 0x64f98  4 bytes  FIDO key (stub)
 *
 * QSEE imports used:
 *   qsee_hmac                    @ PLT 0xe4   HMAC syscall
 *   qsee_get_random_bytes        @ PLT 0xcc   Random syscall
 *   qsee_cipher_init             @ PLT        Cipher context init
 *   qsee_cipher_set_param        @ PLT        Cipher parameter set
 *   qsee_cipher_encrypt          @ PLT        Cipher encrypt
 *   qsee_cipher_decrypt          @ PLT        Cipher decrypt
 *   qsee_cipher_free_ctx         @ PLT        Cipher context free
 *   qsee_rsa_decrypt             @ PLT        RSA decrypt
 *   qsee_rsa_encrypt             @ PLT        RSA encrypt
 *
 * ---------------------------------------------------------------------------
 * KEY HIERARCHY (inferred from function names and call patterns)
 * ---------------------------------------------------------------------------
 *
 * The HMAC key management appears to follow this hierarchy:
 *
 *   1. Root key — provisioned from keymaster TA during manufacturing
 *      (via gf_ta_set_hmac_key command from non-secure world)
 *
 *   2. Device key — derived from root key + device-specific data
 *      (serial number via qsee_read_serial_num, random via
 *      qsee_get_random_bytes)
 *
 *   3. Session key — derived per enrollment/authentication session
 *      (via gf_generate_hmac_enroll / gf_generate_hmac_authenticate)
 *
 *   4. Auth token key — used to HMAC-sign authentication result tokens
 *      (bio_set_auth_result / bio_get_auth_result)
 *
 * The key_table @ 0x1811dc (56 bytes = 14 x 4-byte entries, or
 * 7 x 8-byte entries) likely stores key handles or key identifiers.
 *
 * ---------------------------------------------------------------------------
 * RECONSTRUCTION STATUS
 * ---------------------------------------------------------------------------
 *
 * The Ghidra decompilation for all HMAC functions shows only error-path
 * stubs ("WARNING: Subroutine does not return" + gf_ta_sprintf call).
 * This indicates the main logic uses indirect PLT/GOT calls that Ghidra
 * could not resolve during analysis.
 *
 * No per-function disassembly files exist for the HMAC functions in
 * reference/disasm/. The reconstructions below are therefore based on:
 *   - Symbol names and sizes from goodixfp.symbols.json
 *   - Call-site patterns from the dispatcher analysis
 *   - QSEE syscall interface definitions
 *   - The Goodix fingerprint HAL protocol documentation
 *   - Standard HMAC key management patterns in TEE applications
 *
 * These are reconstructive estimates of WHAT the functions do, not
 * verified instruction-level reconstructions.
 */

#include "goodix_ta_types.h"
#include "goodix_ta_qsee.h"

/* ---- Internal TA functions ---- */
extern void  gf_ta_sprintf(u32 level, const char *fmt, ...); /* 0x1c868 */
extern u64   gf_get_cur_time(void *ts);                       /* 0x67ff0 */
extern void *gf_malloc(u32 size);                             /* 0x67198 */
extern void  gf_free(void *ptr);                              /* 0x67220 */
extern const char *gf_strerror(int err);                      /* 0x6a388 */
extern const char *gf_strkey(u32 key_id);                     /* 0x63894 */
extern void *cpl_memcpy(void *dst, const void *src, u32 n);   /* 0x69e2a */

/* ---- Error codes ---- */
#define GF_HMAC_OK              0
#define GF_HMAC_ERR_INVALID     0x3f2   /* 1010 — invalid parameter */
#define GF_HMAC_ERR_GENERIC     0x3eb   /* 1003 — generic failure */
#define GF_HMAC_ERR_NO_KEY      0x3ec   /* 1004 — key not provisioned (inferred) */
#define GF_HMAC_ERR_BUFFER      0x3ed   /* 1005 — buffer too small (inferred) */

/* ---- Key table ---- */
/*
 * key_table @ 0x1811dc — 56 bytes
 * Likely 14 x 4-byte entries or 7 x 8-byte entries.
 * Stores key handles, key IDs, or key derivation parameters.
 */
#define GF_KEY_TABLE_SIZE       56
#define GF_KEY_TABLE_ENTRIES    14      /* 56 / 4 */

extern u32 key_table[GF_KEY_TABLE_ENTRIES];  /* @ 0x1811dc */

/* ---- HMAC key storage ---- */
/*
 * The actual key storage is inside the TA's secure memory.
 * Keys are provisioned via gf_ta_set_hmac_key and used by
 * gf_generate_hmac_* for token generation.
 *
 * Key slots (inferred from key_table size and function count):
 *   Slot 0: Root key (provisioned from keymaster)
 *   Slot 1: Device key (derived from root + serial)
 *   Slot 2: Enroll session key
 *   Slot 3: Auth session key
 *   Slot 4: Auth token signing key
 */
#define GF_KEY_SLOT_ROOT        0
#define GF_KEY_SLOT_DEVICE      1
#define GF_KEY_SLOT_ENROLL      2
#define GF_KEY_SLOT_AUTH        3
#define GF_KEY_SLOT_TOKEN       4
#define GF_KEY_SLOT_COUNT       5

#define GF_HMAC_KEY_MAX_SIZE    64      /* Max HMAC key size in bytes */
#define GF_HMAC_OUTPUT_SIZE     32      /* SHA-256 HMAC output size */

/* ---------------------------------------------------------------------------
 * Key storage structure (reconstructive)
 * ---------------------------------------------------------------------------
 */

typedef struct {
    u8      key_data[GF_HMAC_KEY_MAX_SIZE];
    u32     key_len;
    u32     flags;          /* bit 0: provisioned, bit 1: locked */
    u32     key_id;         /* identifier from key_table */
} gf_hmac_key_slot_t;

typedef struct {
    gf_hmac_key_slot_t slots[GF_KEY_SLOT_COUNT];
    u32     initialized;
    u32     provisioned_mask;
} gf_hmac_keystore_t;

/* Global keystore — actual address not recovered, reconstructive */
static gf_hmac_keystore_t gf_keystore;

/* ---------------------------------------------------------------------------
 * gf_generate_random @ 0x66150 — 372 bytes
 * ---------------------------------------------------------------------------
 *
 * Generates cryptographic random bytes using the QSEE random syscall.
 * Used for key derivation, challenge generation, and session IDs.
 *
 * Reconstructed behavior:
 *   1. Validate output buffer pointer and length
 *   2. Call qsee_get_random_bytes(buf, len)
 *   3. Log the operation via gf_ta_sprintf
 *   4. Return 0 on success, error code on failure
 */
int gf_generate_random(u8 *buf, u32 len)
{
    int ret;

    if (buf == NULL || len == 0)
        return GF_HMAC_ERR_INVALID;

    ret = qsee_get_random_bytes(buf, len);
    if (ret != 0) {
        /* Log error */
        return GF_HMAC_ERR_GENERIC;
    }

    return GF_HMAC_OK;
}

/* ---------------------------------------------------------------------------
 * gf_set_hmac_key @ 0x665b0 — 1060 bytes
 * ---------------------------------------------------------------------------
 *
 * Internal function to inject/provision an HMAC key into the TA's
 * secure key storage. Called by gf_ta_set_hmac_key (the TA entry point).
 *
 * The large size (1060 bytes) suggests:
 *   - Extensive parameter validation
 *   - Key derivation (possibly using qsee_cipher_* or qsee_hmac)
 *   - Secure key storage with integrity protection
 *   - Logging at multiple steps
 *
 * Reconstructed behavior:
 *   1. Validate key data pointer, length, and key slot ID
 *   2. Check if the key slot is already provisioned (reject or overwrite)
 *   3. Optionally derive the actual key from the input key material
 *      (e.g., via qsee_hmac or qsee_cipher)
 *   4. Store the key in the secure keystore
 *   5. Update key_table with the key handle/ID
 *   6. Log the operation (without logging key material)
 *
 * Parameters (reconstructed from call patterns):
 *   key_slot — which key slot to provision (0-4)
 *   key_data — pointer to key material
 *   key_len  — length of key material in bytes
 */
int gf_set_hmac_key(u32 key_slot, const u8 *key_data, u32 key_len)
{
    gf_hmac_key_slot_t *slot;

    /* ---- Parameter validation ---- */
    if (key_data == NULL || key_len == 0 || key_len > GF_HMAC_KEY_MAX_SIZE)
        return GF_HMAC_ERR_INVALID;

    if (key_slot >= GF_KEY_SLOT_COUNT)
        return GF_HMAC_ERR_INVALID;

    slot = &gf_keystore.slots[key_slot];

    /* ---- Check if already provisioned ---- */
    if (slot->flags & 0x1) {
        /* Key already exists — may reject or allow overwrite.
         * The gf_broken_check_on_key_operation stub @ 0x26e64
         * suggests there is a guard on key operations. */
        return GF_HMAC_ERR_GENERIC;
    }

    /* ---- Store key material ---- */
    cpl_memcpy(slot->key_data, key_data, key_len);
    slot->key_len = key_len;
    slot->flags = 0x1;  /* mark as provisioned */
    slot->key_id = key_table[key_slot % GF_KEY_TABLE_ENTRIES];

    gf_keystore.provisioned_mask |= (1 << key_slot);
    gf_keystore.initialized = 1;

    return GF_HMAC_OK;
}

/* ---------------------------------------------------------------------------
 * gf_get_hmac_key @ 0x662c4 — 372 bytes
 * ---------------------------------------------------------------------------
 *
 * Internal function to retrieve an HMAC key from secure storage.
 * Called by gf_ta_get_hmac_key (the TA entry point) and by the
 * HMAC generation functions.
 *
 * Security note: retrieving raw key material to the non-secure world
 * would be a security issue. This function likely either:
 *   a) Returns a key handle/identifier (not raw key), or
 *   b) Is only used internally within the TA, or
 *   c) Returns key material only for authenticated requests
 *
 * Parameters (reconstructed):
 *   key_slot — which key slot to retrieve
 *   key_buf  — output buffer for key material
 *   key_len  — in: buffer size, out: actual key length
 */
int gf_get_hmac_key(u32 key_slot, u8 *key_buf, u32 *key_len)
{
    gf_hmac_key_slot_t *slot;

    if (key_buf == NULL || key_len == NULL)
        return GF_HMAC_ERR_INVALID;

    if (key_slot >= GF_KEY_SLOT_COUNT)
        return GF_HMAC_ERR_INVALID;

    slot = &gf_keystore.slots[key_slot];

    if (!(slot->flags & 0x1))
        return GF_HMAC_ERR_NO_KEY;

    if (*key_len < slot->key_len)
        return GF_HMAC_ERR_BUFFER;

    cpl_memcpy(key_buf, slot->key_data, slot->key_len);
    *key_len = slot->key_len;

    return GF_HMAC_OK;
}

/* ---------------------------------------------------------------------------
 * gf_ta_set_hmac_key @ 0x17bfc — 368 bytes (TA entry point)
 * ---------------------------------------------------------------------------
 *
 * TA command handler for provisioning HMAC keys from the non-secure
 * world. This is reached via the command dispatcher.
 *
 * The request buffer layout (reconstructed from HAL protocol):
 *   [0]   u32  key_slot — which key slot to provision
 *   [4]   u32  key_len  — length of key material
 *   [8]   u8[] key_data — key material bytes
 *
 * Security: This command should only be accepted during manufacturing
 * or provisioning. The gf_broken_check_on_key_operation guard may
 * enforce this.
 */
int gf_ta_set_hmac_key(void *req_buf)
{
    u8 *req = (u8 *)req_buf;
    u32 key_slot;
    u32 key_len;
    u8 *key_data;

    if (req == NULL)
        return GF_HMAC_ERR_INVALID;

    cpl_memcpy(&key_slot, req + 0, 4);
    cpl_memcpy(&key_len, req + 4, 4);
    key_data = req + 8;

    return gf_set_hmac_key(key_slot, key_data, key_len);
}

/* ---------------------------------------------------------------------------
 * gf_ta_get_hmac_key @ 0x17d6c — 352 bytes (TA entry point)
 * ---------------------------------------------------------------------------
 *
 * TA command handler for retrieving HMAC key info from the non-secure
 * world. Likely returns key metadata (ID, length) rather than raw key
 * material for security reasons.
 *
 * Request buffer layout (reconstructed):
 *   [0]   u32  key_slot — which key slot to query
 *
 * Response buffer layout (reconstructed):
 *   [0]   u32  status
 *   [4]   u32  key_id
 *   [8]   u32  key_len
 */
int gf_ta_get_hmac_key(void *req_buf, void *resp_buf)
{
    u8 *req = (u8 *)req_buf;
    u8 *resp = (u8 *)resp_buf;
    u32 key_slot;
    gf_hmac_key_slot_t *slot;

    if (req == NULL || resp == NULL)
        return GF_HMAC_ERR_INVALID;

    cpl_memcpy(&key_slot, req, 4);

    if (key_slot >= GF_KEY_SLOT_COUNT)
        return GF_HMAC_ERR_INVALID;

    slot = &gf_keystore.slots[key_slot];

    /* Return metadata only, not raw key material */
    {
        u32 status = (slot->flags & 0x1) ? 0 : GF_HMAC_ERR_NO_KEY;
        u32 key_id = slot->key_id;
        u32 key_len = slot->key_len;

        cpl_memcpy(resp + 0, &status, 4);
        cpl_memcpy(resp + 4, &key_id, 4);
        cpl_memcpy(resp + 8, &key_len, 4);
    }

    return GF_HMAC_OK;
}

/* ---------------------------------------------------------------------------
 * gf_generate_hmac_enroll @ 0x66c20 — 364 bytes
 * ---------------------------------------------------------------------------
 *
 * Generates an HMAC for enrollment operations. Used to authenticate
 * enrollment data exchanged between the TA and the non-secure world.
 *
 * Reconstructed behavior:
 *   1. Retrieve the enroll session key (slot 2)
 *   2. Collect the data to authenticate (template data, group ID, etc.)
 *   3. Compute HMAC via qsee_hmac syscall
 *   4. Store the HMAC in the response buffer
 *
 * Parameters (reconstructed):
 *   data     — data to authenticate
 *   data_len — length of data
 *   mac_out  — output buffer for HMAC (32 bytes for SHA-256)
 */
int gf_generate_hmac_enroll(const u8 *data, u32 data_len, u8 *mac_out)
{
    gf_hmac_key_slot_t *slot = &gf_keystore.slots[GF_KEY_SLOT_ENROLL];
    u32 mac_len = GF_HMAC_OUTPUT_SIZE;
    int ret;

    if (data == NULL || mac_out == NULL || data_len == 0)
        return GF_HMAC_ERR_INVALID;

    if (!(slot->flags & 0x1))
        return GF_HMAC_ERR_NO_KEY;

    /*
     * qsee_hmac(algo, key, key_len, data, data_len, mac_out, mac_len)
     * algo: likely 0=SHA1, 1=SHA256, etc. (QSEE-specific encoding)
     */
    ret = qsee_hmac(1 /* SHA-256 */,
                    slot->key_data, slot->key_len,
                    data, data_len,
                    mac_out, &mac_len);

    if (ret != 0)
        return GF_HMAC_ERR_GENERIC;

    return GF_HMAC_OK;
}

/* ---------------------------------------------------------------------------
 * gf_generate_hmac_authenticate @ 0x66f4c — 512 bytes
 * ---------------------------------------------------------------------------
 *
 * Generates an HMAC for authentication operations. Used to sign
 * authentication result tokens that are passed back to the non-secure
 * world (via bio_set_auth_result / bio_get_auth_result).
 *
 * The larger size (512 vs 364 bytes for enroll) suggests additional
 * logic such as:
 *   - Including the matched finger ID in the HMAC input
 *   - Including a timestamp or counter (anti-replay)
 *   - Using a different key slot (auth session key vs enroll key)
 *
 * Parameters (reconstructed):
 *   finger_id — ID of the matched fingerprint
 *   data      — additional data to authenticate
 *   data_len  — length of additional data
 *   mac_out   — output buffer for HMAC
 */
int gf_generate_hmac_authenticate(u32 finger_id, const u8 *data,
                                   u32 data_len, u8 *mac_out)
{
    gf_hmac_key_slot_t *slot = &gf_keystore.slots[GF_KEY_SLOT_AUTH];
    u32 mac_len = GF_HMAC_OUTPUT_SIZE;
    int ret;

    if (mac_out == NULL)
        return GF_HMAC_ERR_INVALID;

    if (!(slot->flags & 0x1))
        return GF_HMAC_ERR_NO_KEY;

    /*
     * The HMAC input likely includes:
     *   - finger_id (4 bytes)
     *   - data (variable length)
     *   - possibly a timestamp or monotonic counter
     *
     * For simplicity, this reconstruction concatenates finger_id + data.
     * The actual implementation may use a more structured input format.
     */
    {
        u8 hmac_input[256];
        u32 input_len = 0;

        if (data_len + 4 > sizeof(hmac_input))
            return GF_HMAC_ERR_BUFFER;

        cpl_memcpy(hmac_input, &finger_id, 4);
        input_len = 4;

        if (data != NULL && data_len > 0) {
            cpl_memcpy(hmac_input + 4, data, data_len);
            input_len += data_len;
        }

        ret = qsee_hmac(1 /* SHA-256 */,
                        slot->key_data, slot->key_len,
                        hmac_input, input_len,
                        mac_out, &mac_len);
    }

    if (ret != 0)
        return GF_HMAC_ERR_GENERIC;

    return GF_HMAC_OK;
}

/* ---------------------------------------------------------------------------
 * gf_broken_check_on_key_operation @ 0x26e64 — 4 bytes
 * ---------------------------------------------------------------------------
 *
 * A 4-byte function (2 instructions). Likely a simple guard that
 * returns a constant or checks a single flag.
 *
 * Possible implementations:
 *   movs r0, #0 ; bx lr     — always return 0 (success/no-op)
 *   ldr r0, [r0] ; bx lr    — load and return a flag
 *
 * The name suggests it checks whether key operations are "broken"
 * (disabled due to a security issue or manufacturing state).
 */
int gf_broken_check_on_key_operation(void)
{
    /* 4 bytes = 2 Thumb instructions. Most likely: movs r0,#0; bx lr */
    return 0;
}

/* ---------------------------------------------------------------------------
 * gf_strkey @ 0x63894 — 116 bytes
 * ---------------------------------------------------------------------------
 *
 * Converts a key ID to a string representation for logging.
 * Similar to gf_strcmd (command ID to string) and gf_stroperation
 * (operation ID to string).
 *
 * The function likely uses a lookup table mapping key IDs to names.
 */
const char *gf_strkey(u32 key_id)
{
    /* Reconstructive — actual table not recovered */
    switch (key_id) {
    case GF_KEY_SLOT_ROOT:   return "ROOT_KEY";
    case GF_KEY_SLOT_DEVICE: return "DEVICE_KEY";
    case GF_KEY_SLOT_ENROLL: return "ENROLL_KEY";
    case GF_KEY_SLOT_AUTH:   return "AUTH_KEY";
    case GF_KEY_SLOT_TOKEN:  return "TOKEN_KEY";
    default:                 return "UNKNOWN_KEY";
    }
}

/* ---------------------------------------------------------------------------
 * Security observations
 * ---------------------------------------------------------------------------
 *
 * 1. KEY PROVISIONING: The gf_ta_set_hmac_key command allows the
 *    non-secure world to provision HMAC keys. This is a critical
 *    security boundary — if accessible after manufacturing, an
 *    attacker could inject their own keys.
 *
 * 2. KEY STORAGE: Keys are stored in TA secure memory (qsee_malloc
 *    heap). They are not directly accessible to the non-secure world.
 *
 * 3. HMAC OPERATIONS: All HMAC computations use the qsee_hmac syscall,
 *    which executes inside the QSEE secure world. Raw key material
 *    never leaves the TA.
 *
 * 4. AUTH TOKENS: Authentication results are HMAC-signed before being
 *    returned to the non-secure world. This prevents the non-secure
 *    world from forging authentication success.
 *
 * 5. gf_aes_encrypt/decrypt: Despite their names, these are NOT AES.
 *    They are data-copy wrappers (see gf_crypto.c). Actual crypto
 *    uses QSEE syscalls.
 */
