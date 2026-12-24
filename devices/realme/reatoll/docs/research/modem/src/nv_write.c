/*
 * ============================================================================
 * nv_write.c — Clean-room reconstruction of modem NV item write function
 * ============================================================================
 *
 * CLASSIFICATION: CLEAN-ROOM RECONSTRUCTION FROM BINARY ANALYSIS
 *
 * This file is a clean-room reconstruction of a function extracted from the
 * Qualcomm MPSS (Modem Processor SubSystem) firmware binary for the
 * Realme 6 Pro (SM7125, codename "reatoll").
 *
 * Origin:
 *   - Binary: modem-code.elf (Hexagon QDSP6 ELF, 15.7 MB)
 *   - Original function VA: 0xc0592474 (Hexagon virtual address)
 *   - Segment: modem.b11 (physical 0x864ad000, size 0x1f5000)
 *   - Decompilation: Ghidra (reference/decomp_c0592474.c)
 *
 * This is NOT original Qualcomm source code. It is a human-readable
 * reconstruction derived from binary analysis, written to document the
 * observed behavior of the firmware. It cannot be compiled and loaded
 * on the device due to PAS (Peripheral Authentication Service) signing
 * requirements enforced by TrustZone.
 *
 * ============================================================================
 */

#include <stdint.h>
#include <string.h>
#include <stdbool.h>

/* ============================================================================
 * Inferred constants
 * ============================================================================ */

/* Maximum number of SIM slots */
#define MAX_SIM_SLOTS           2

/* Size of the NV item data buffer (128 bytes observed) */
#define NV_ITEM_BUFFER_SIZE     128

/* Number of ASCII digits parsed for BCD conversion (15 observed) */
#define BCD_DIGIT_COUNT         15

/* Number of packed BCD bytes produced (7 bytes) */
#define BCD_PACKED_SIZE         7

/* Bytes per slot entry in the cache array (9 observed) */
#define CACHE_ENTRY_SIZE        9

/* QMI message ID (observed in decompilation).
 * Note: The QMI service ID (3) is hardcoded inside qmi_dispatch. */
#define QMI_MSG_ID_NOTIFY       0x15

/* Size of the verification comparison (6 bytes observed) */
#define VERIFY_DATA_SIZE        6

/* DIAG log codes observed in the decompiled function */
#define DIAG_LOG_NV_WRITE_ENTRY   0xf82021b0
#define DIAG_LOG_QMI_FAIL_WRITE   0xf82021b8
#define DIAG_LOG_VERIFY_FAIL_WRITE 0xf82021c0
#define DIAG_LOG_NV_WRITE_OK      0xf82021c8

/* Return codes */
#define NV_WRITE_SUCCESS         0
#define NV_WRITE_ERROR           4

/* ============================================================================
 * Inferred data structures
 * ============================================================================ */

/*
 * NV write request structure.
 *
 * Reconstructed from parameter access patterns in the decompiled function:
 *   param_1 + 0x08  → pointer to request data structure
 *   param_1 + 0x0c  → slot index (uint16_t)
 *   request_data + 0x08  → NV item ID (uint32_t)
 *   request_data + 0x10  → pointer to NV data buffer
 *   nv_data + 0x80..0x94 → 18 bytes of header/verification data
 */
struct nv_write_request {
    uint32_t reserved0;         /* +0x00 */
    uint32_t reserved1;         /* +0x04 */
    void    *request_data;      /* +0x08: pointer to struct nv_write_data */
    uint16_t slot;              /* +0x0c: SIM slot index */
    uint16_t reserved2;         /* +0x0e */
};

struct nv_write_data {
    uint32_t reserved0;         /* +0x00 */
    uint32_t reserved1;         /* +0x04 */
    uint32_t nv_item_id;        /* +0x08: NV item identifier */
    uint32_t reserved2;         /* +0x0c */
    uint8_t *nv_data_ptr;       /* +0x10: pointer to NV item data */
};

/*
 * Per-slot cache entry (same layout as nv_read.c)
 */
struct nv_device_id_cache_entry {
    uint8_t  length;
    uint8_t  flags;
    uint8_t  bcd_data[BCD_PACKED_SIZE];
};

/* ============================================================================
 * External function declarations (inferred from decompilation)
 * ============================================================================ */

extern uint32_t nv_item_get_size(uint16_t item_id);
extern int nv_item_read(uint16_t item_id, uint32_t offset,
                        void *buffer, uint32_t buf_size, uint32_t slot);
extern int nv_item_write(uint16_t item_id, uint32_t offset,
                         const void *buffer, uint32_t buf_size,
                         uint16_t slot);
extern uint32_t qmi_dispatch(void *req_buf, uint32_t req_len,
                             void *txn_handle, void *resp_buf,
                             uint32_t resp_len, void *flags,
                             uint32_t flags_len, uint16_t msg_id);
extern void qmi_process_response(uint64_t *txn_handle, uint32_t service_id);
extern int fw_memcmp(const void *s1, const void *s2, size_t n);
extern void *fw_memcpy(void *dst, const void *src, size_t n);
extern void diag_log(uint32_t log_code, ...);

/* ============================================================================
 * Global data (addresses from decompilation)
 * ============================================================================ */

/* Cache array for device ID data (DAT_d0594c98) */
extern uint8_t nv_device_id_cache[MAX_SIM_SLOTS * CACHE_ENTRY_SIZE];

/* Per-slot valid flags (DAT_d0594d2c) */
extern uint8_t nv_device_id_valid[MAX_SIM_SLOTS];

/* Per-slot busy flags (inferred from unaff_GP + 0x3a9 access) */
extern uint8_t nv_slot_busy[MAX_SIM_SLOTS];

/*
 * Verification data global (DAT_d0594eca through DAT_d0594ecf).
 * 6 bytes used for response verification via memcmp.
 */
extern const uint8_t nv_verify_data[VERIFY_DATA_SIZE];

/* QMI request template (DAT_c0b16c20) */
extern const uint8_t qmi_request_template[NV_ITEM_BUFFER_SIZE];

/* ============================================================================
 * BCD parsing helper (same algorithm as nv_read.c)
 * ============================================================================ */

static bool parse_bcd_digits(const int8_t *ascii_digits,
                             uint32_t digits_count,
                             uint8_t *bcd_out,
                             uint32_t bcd_size)
{
    uint32_t src_idx = 1;
    uint32_t dst_idx = 0;

    while (src_idx < digits_count && dst_idx < bcd_size) {
        int8_t lo_char = ascii_digits[src_idx];
        int8_t hi_char = ascii_digits[src_idx + 1];

        if ((char)(lo_char - 0x30) > 9)
            return false;
        if ((char)(hi_char - 0x30) > 9)
            return false;

        bcd_out[dst_idx] = (uint8_t)((lo_char - 0x30) & 0x0f) |
                           (uint8_t)((hi_char - 0x30) << 4);

        src_idx += 2;
        dst_idx++;
    }

    return true;
}

/* ============================================================================
 * Main function: NV item write with verification
 * ============================================================================ */

/*
 * nv_write_device_id - Write device identifier NV item with verification
 *
 * @request: Pointer to the NV write request structure
 *
 * This function:
 *   1. Extracts the NV item ID and data from the request
 *   2. Sends a QMI request to the AP for verification/authorization
 *   3. Verifies the QMI response against expected data (6-byte memcmp)
 *   4. Writes the NV item to EFS
 *   5. Parses BCD digits from the response and updates the cache
 *
 * Return: 0 on success, 4 on error
 *
 * Original VA: 0xc0592474
 * Original decompiled name: FUN_c0592474
 */
int nv_write_device_id(struct nv_write_request *request)
{
    uint8_t  qmi_req[NV_ITEM_BUFFER_SIZE];
    uint8_t  qmi_resp[NV_ITEM_BUFFER_SIZE];
    int8_t   bcd_source[16];
    uint64_t txn_handle = 0;
    uint64_t reserved1 = 0;
    uint32_t reserved2 = 0;
    uint8_t  flags[3] = { 1, 0, 1 };
    uint8_t  verify_buf[VERIFY_DATA_SIZE];
    struct nv_write_data *write_data;
    uint8_t *nv_data_ptr;
    uint32_t nv_item_id;
    uint32_t nv_size;
    uint16_t slot;
    int      status;
    uint32_t dispatch_result;
    struct nv_device_id_cache_entry *cache_entry;

    /* -------------------------------------------------------------------------
     * Step 0: Log function entry
     * -------------------------------------------------------------------------
     */
    diag_log(DIAG_LOG_NV_WRITE_ENTRY);

    /* -------------------------------------------------------------------------
     * Step 1: Extract request parameters
     * -------------------------------------------------------------------------
     * The request structure is accessed via pointer indirection:
     *   request→+0x08 = write_data pointer
     *   write_data→+0x08 = NV item ID
     *   write_data→+0x10 = NV data buffer pointer
     *   request→+0x0c = slot index (uint16_t)
     */
    if (request == NULL || request->request_data == NULL)
        return NV_WRITE_ERROR;

    write_data = (struct nv_write_data *)request->request_data;
    nv_item_id  = write_data->nv_item_id;
    nv_data_ptr = write_data->nv_data_ptr;
    slot        = request->slot;

    if (nv_data_ptr == NULL || slot >= MAX_SIM_SLOTS)
        return NV_WRITE_ERROR;

    /* -------------------------------------------------------------------------
     * Step 2: Prepare QMI request
     * -------------------------------------------------------------------------
     * Copy 128 bytes from the NV data buffer into the QMI request.
     * Extract 18 bytes from offset 0x80 of the NV data as verification info.
     */
    fw_memcpy(qmi_req, nv_data_ptr, NV_ITEM_BUFFER_SIZE);

    /*
     * The decompiled code extracts fields from nv_data_ptr+0x80 through
     * nv_data_ptr+0x94 (18 bytes total) into local variables.
     * These appear to be header/verification fields for the QMI exchange.
     *
     * Layout observed:
     *   +0x80: 8 bytes → txn_handle (local_c0)
     *   +0x88: 8 bytes → reserved1  (local_b8)
     *   +0x90: 4 bytes → reserved2  (local_b0)
     *   +0x94: 1 byte  → flags      (local_ac)
     */
    txn_handle = *(uint64_t *)(nv_data_ptr + 0x80);
    reserved1  = *(uint64_t *)(nv_data_ptr + 0x88);
    reserved2  = *(uint32_t *)(nv_data_ptr + 0x90);

    /* Copy QMI template into response buffer */
    fw_memcpy(qmi_resp, qmi_request_template, NV_ITEM_BUFFER_SIZE);

    /* -------------------------------------------------------------------------
     * Step 3: Send QMI request via dispatch
     * -------------------------------------------------------------------------
     * Original call: FUN_c0595a0c(auStack_150, 0x80, &local_c0, auStack_9b,
     *                              0x80, &local_1b, 3, 0x15)
     */
    dispatch_result = qmi_dispatch(qmi_req, NV_ITEM_BUFFER_SIZE,
                                   &txn_handle,
                                   qmi_resp, NV_ITEM_BUFFER_SIZE,
                                   flags, 3,
                                   QMI_MSG_ID_NOTIFY);

    if (dispatch_result != 0) {
        diag_log(DIAG_LOG_QMI_FAIL_WRITE);
        return NV_WRITE_ERROR;
    }

    /* -------------------------------------------------------------------------
     * Step 4: Process response and verify
     * -------------------------------------------------------------------------
     */
    qmi_process_response(&txn_handle, QMI_MSG_ID_NOTIFY);

    /*
     * Build the 6-byte verification value from global data.
     * The decompiled code constructs this from individual byte reads:
     *   local_a0 = CONCAT11(DAT_d0594ecf, DAT_d0594ece)       → 2 bytes
     *   local_a4 = CONCAT22(CONCAT11(DAT_d0594ecd, DAT_d0594ecc),
     *                        CONCAT11(DAT_d0594ecb, DAT_d0594eca)) → 4 bytes
     *
     * Total: 6 bytes compared against response data.
     */
    verify_buf[0] = nv_verify_data[0];  /* DAT_d0594eca */
    verify_buf[1] = nv_verify_data[1];  /* DAT_d0594ecb */
    verify_buf[2] = nv_verify_data[2];  /* DAT_d0594ecc */
    verify_buf[3] = nv_verify_data[3];  /* DAT_d0594ecd */
    verify_buf[4] = nv_verify_data[4];  /* DAT_d0594ece */
    verify_buf[5] = nv_verify_data[5];  /* DAT_d0594ecf */

    /*
     * Compare the first 6 bytes of the transaction handle area
     * against the verification data.
     */
    status = fw_memcmp(&txn_handle, verify_buf, VERIFY_DATA_SIZE);

    if (status != 0) {
        /* Verification failed — response data doesn't match expected */
        diag_log(DIAG_LOG_VERIFY_FAIL_WRITE);
        return NV_WRITE_ERROR;
    }

    /* -------------------------------------------------------------------------
     * Step 5: Mark slot as busy and write NV item to EFS
     * -------------------------------------------------------------------------
     */
    nv_slot_busy[slot] = 1;

    nv_size = nv_item_get_size((uint16_t)nv_item_id);
    status = nv_item_write((uint16_t)nv_item_id, 0,
                           nv_data_ptr, nv_size, slot);

    if (status != 0) {
        /* NV write to EFS failed */
        nv_slot_busy[slot] = 0;
        return NV_WRITE_ERROR;
    }

    /* -------------------------------------------------------------------------
     * Step 6: Parse BCD digits and update cache
     * -------------------------------------------------------------------------
     * Same BCD parsing as the read path — extract 15 ASCII digits
     * from offset 6 of the transaction handle area.
     */
    fw_memcpy(bcd_source, (uint8_t *)&txn_handle + 6, BCD_DIGIT_COUNT);

    /*
     * Only slots 0 and 1 are handled (observed: uVar8 < 2 check).
     * The cache entry is at index slot * 9.
     */
    if (slot < MAX_SIM_SLOTS) {
        cache_entry = (struct nv_device_id_cache_entry *)
                      &nv_device_id_cache[slot * CACHE_ENTRY_SIZE];

        cache_entry->length = 8;
        cache_entry->flags  = 0;

        if (!parse_bcd_digits(bcd_source, BCD_DIGIT_COUNT,
                              cache_entry->bcd_data, BCD_PACKED_SIZE)) {
            nv_slot_busy[slot] = 0;
            return NV_WRITE_SUCCESS;  /* BCD parse fail is not a hard error */
        }

        /*
         * Log successful write with the parsed data.
         * The decompiled code calls:
         *   FUN_c056e004(0xf82021c8, cache[0], cache[1], cache[2])
         * passing the length, flags, and first BCD byte.
         */
        diag_log(DIAG_LOG_NV_WRITE_OK,
                 cache_entry->length,
                 cache_entry->flags,
                 cache_entry->bcd_data[0]);

        /* Mark slot as valid */
        nv_device_id_valid[slot] = 1;
    }

    /* Clear busy flag */
    nv_slot_busy[slot] = 0;

    return NV_WRITE_SUCCESS;
}

/* ============================================================================
 * End of clean-room reconstruction
 * ============================================================================
 *
 * Summary of reconstruction decisions:
 *
 * 1. Function name "nv_write_device_id" chosen to mirror nv_read_device_id,
 *    as both functions operate on the same NV item (0xc356) and use
 *    identical BCD parsing logic.
 *
 * 2. The request structure layout is inferred from pointer arithmetic
 *    in the decompiled output. Field offsets may not be exact.
 *
 * 3. The 6-byte verification step (memcmp against global data at
 *    DAT_d0594eca-cf) suggests an authorization or integrity check
 *    before allowing the NV write to proceed.
 *
 * 4. The "busy" flag (unaff_GP + 0x3a9 in decompilation) is modeled as
 *    a per-slot array. The exact global variable address is not fully
 *    resolved from the decompiled output.
 *
 * 5. Return code 4 indicates error (observed in decompilation).
 *    Return code 0 indicates success.
 *
 * 6. The BCD parsing failure path returns SUCCESS (0) rather than ERROR,
 *    matching the decompiled control flow where the function returns 0
 *    after the digit validation loop exits early.
 *
 * ============================================================================
 */
