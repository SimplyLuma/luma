/*
 * ============================================================================
 * nv_read.c — Clean-room reconstruction of modem NV item read function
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
 *   - Original function VA: 0xc0590d9c (Hexagon virtual address)
 *   - Segment: modem.b11 (physical 0x864ad000, size 0x1f5000)
 *   - Decompilation: Ghidra (reference/decomp_c0590d9c.c)
 *
 * This is NOT original Qualcomm source code. It is a human-readable
 * reconstruction derived from binary analysis, written to document the
 * observed behavior of the firmware. It cannot be compiled and loaded
 * on the device due to PAS (Peripheral Authentication Service) signing
 * requirements enforced by TrustZone.
 *
 * The reconstruction follows the control flow and data transformations
 * observed in the decompiled output, but uses descriptive names and
 * structures inferred from context and cross-referenced with open-source
 * host-side protocol implementations (rmtfs, diag-router, libqmi).
 *
 * ============================================================================
 */

#include <stdint.h>
#include <string.h>
#include <stdbool.h>

/* ============================================================================
 * Inferred constants
 * ============================================================================ */

/* NV item ID observed in the decompiled function.
 * Based on the BCD digit parsing (15 ASCII digits), this is likely an
 * IMEI or similar device identifier. */
#define NV_ITEM_DEVICE_ID       0xc356

/* Maximum number of SIM slots supported (inferred from slot-indexed access) */
#define MAX_SIM_SLOTS           2

/* Size of the NV item data buffer (128 bytes observed in decompilation) */
#define NV_ITEM_BUFFER_SIZE     128

/* Number of ASCII digits parsed for BCD conversion (15 observed) */
#define BCD_DIGIT_COUNT         15

/* Number of packed BCD bytes produced (7 bytes = 14 digits, 1 unused) */
#define BCD_PACKED_SIZE         7

/* Bytes per slot entry in the cache array (9 observed) */
#define CACHE_ENTRY_SIZE        9

/* QMI message ID used for the notification (0x15 = 21 observed).
 * Note: The QMI service ID (3) is hardcoded inside qmi_dispatch. */
#define QMI_MSG_ID_NOTIFY       0x15

/* DIAG log codes observed in the decompiled function */
#define DIAG_LOG_NV_READ_STATUS  0xf82020f8
#define DIAG_LOG_QMI_FAIL_READ   0xf8202100
#define DIAG_LOG_VERIFY_FAIL     0xf8202108

/* ============================================================================
 * Inferred data structures
 * ============================================================================ */

/*
 * Per-slot cache entry for the device identifier.
 *
 * Layout observed in decompilation (DAT_d0594c98 array):
 *   [0]    Length field (set to 8)
 *   [1]    Flags field (set to 0)
 *   [2..8] Packed BCD data (7 bytes)
 *
 * The cache is indexed by slot: cache[slot * CACHE_ENTRY_SIZE]
 */
struct nv_device_id_cache_entry {
    uint8_t  length;                    /* Always 8 */
    uint8_t  flags;                     /* Always 0 */
    uint8_t  bcd_data[BCD_PACKED_SIZE]; /* Packed BCD digits */
};

/*
 * QMI message context passed to the dispatch function.
 * Reconstructed from stack layout in decompilation.
 */
struct qmi_notify_context {
    uint8_t  request_buf[NV_ITEM_BUFFER_SIZE];   /* Request data */
    uint8_t  response_buf[NV_ITEM_BUFFER_SIZE];  /* Response data */
    uint64_t txn_handle;                          /* Transaction handle */
    uint64_t reserved1;
    uint32_t reserved2;
    uint8_t  flags[3];                            /* [0]=1, [1]=0, [2]=1 */
    uint32_t expected_txn;                        /* Expected transaction ID */
};

/* ============================================================================
 * External function declarations (inferred from decompilation)
 *
 * These represent functions internal to the modem firmware. Their exact
 * signatures are reconstructed from call sites in the decompiled output.
 * ============================================================================ */

/* Get the size of an NV item by ID */
extern uint32_t nv_item_get_size(uint16_t item_id);

/* Read an NV item from EFS into a buffer */
extern int nv_item_read(uint16_t item_id, uint32_t offset,
                        void *buffer, uint32_t buf_size,
                        uint32_t slot);

/* Write an NV item to EFS from a buffer */
extern int nv_item_write(uint16_t item_id, uint32_t offset,
                         const void *buffer, uint32_t buf_size,
                         uint16_t slot);

/* QMI message dispatch (see qmi_dispatch.c for reconstruction) */
extern uint32_t qmi_dispatch(void *req_buf, uint32_t req_len,
                             void *txn_handle, void *resp_buf,
                             uint32_t resp_len, void *flags,
                             uint32_t flags_len, uint16_t msg_id);

/* QMI response cleanup / processing */
extern void qmi_process_response(uint64_t *txn_handle, uint32_t service_id);

/* Get expected transaction ID for verification */
extern uint32_t qmi_get_expected_txn(void);

/* DIAG logging function */
extern void diag_log(uint32_t log_code, ...);

/* Memory copy (firmware internal) */
extern void *fw_memcpy(void *dst, const void *src, size_t n);

/* ============================================================================
 * Global data (addresses from decompilation)
 * ============================================================================ */

/*
 * Cache array for device ID data, indexed by SIM slot.
 * Original address: DAT_d0594c98 (Hexagon VA)
 * Each slot occupies CACHE_ENTRY_SIZE (9) bytes.
 */
extern uint8_t nv_device_id_cache[MAX_SIM_SLOTS * CACHE_ENTRY_SIZE];

/*
 * Per-slot valid flags.
 * Original address: DAT_d0594d2c (Hexagon VA)
 * Set to 1 when the slot contains valid data.
 */
extern uint8_t nv_device_id_valid[MAX_SIM_SLOTS];

/*
 * Global data source for QMI request template.
 * Original address: DAT_c0b16c20 (Hexagon VA)
 * 128 bytes copied into the request buffer.
 */
extern const uint8_t qmi_request_template[NV_ITEM_BUFFER_SIZE];

/* ============================================================================
 * BCD parsing helper
 * ============================================================================ */

/*
 * parse_bcd_digits - Convert ASCII digits to packed BCD format
 *
 * @ascii_digits:  Source buffer containing ASCII digit characters ('0'-'9')
 * @digits_count:  Number of ASCII digits to parse (typically 15)
 * @bcd_out:       Output buffer for packed BCD (2 digits per byte)
 * @bcd_size:      Size of the output buffer
 *
 * Returns: true on success, false if any character is not a valid digit.
 *
 * Algorithm (from decompilation):
 *   For each pair of ASCII digits at positions (1,2), (3,4), ... (13,14):
 *     - Validate both are '0'-'9' (digit - '0' <= 9)
 *     - Pack: bcd[i/2] = (digit[odd] - '0') | (digit[even] << 4)
 *
 * Note: The decompiled loop starts at index 1 (not 0), suggesting the
 * first byte at index 0 may be a prefix or type identifier.
 */
static bool parse_bcd_digits(const int8_t *ascii_digits,
                             uint32_t digits_count,
                             uint8_t *bcd_out,
                             uint32_t bcd_size)
{
    uint32_t src_idx = 1;   /* Start at index 1 (observed in decompilation) */
    uint32_t dst_idx = 0;

    while (src_idx < digits_count && dst_idx < bcd_size) {
        int8_t lo_char = ascii_digits[src_idx];
        int8_t hi_char = ascii_digits[src_idx + 1];

        /* Validate: character must be '0'-'9' (ASCII 0x30-0x39) */
        if ((char)(lo_char - 0x30) > 9)
            return false;
        if ((char)(hi_char - 0x30) > 9)
            return false;

        /* Pack two digits into one byte:
         *   low nibble  = first digit  (odd index)
         *   high nibble = second digit (even index)
         */
        bcd_out[dst_idx] = (uint8_t)((lo_char - 0x30) & 0x0f) |
                           (uint8_t)((hi_char - 0x30) << 4);

        src_idx += 2;
        dst_idx++;
    }

    return true;
}

/* ============================================================================
 * Main function: NV item read with BCD parsing
 * ============================================================================ */

/*
 * nv_read_device_id - Read device identifier NV item and cache parsed result
 *
 * @slot: SIM slot index (0 or 1)
 *
 * This function:
 *   1. Reads NV item 0xc356 from EFS (128 bytes)
 *   2. Sends a QMI notification to the AP
 *   3. Waits for and verifies the QMI response
 *   4. Parses 15 ASCII digits from the response into packed BCD
 *   5. Stores the result in the per-slot cache
 *
 * Return: void (errors are logged via DIAG, not returned)
 *
 * Original VA: 0xc0590d9c
 * Original decompiled name: FUN_c0590d9c
 */
void nv_read_device_id(uint32_t slot)
{
    uint8_t  nv_data[NV_ITEM_BUFFER_SIZE];
    uint8_t  qmi_req[NV_ITEM_BUFFER_SIZE];
    uint8_t  qmi_resp[NV_ITEM_BUFFER_SIZE];
    int8_t   bcd_source[16];
    uint32_t nv_size;
    int      status;
    uint32_t dispatch_result;
    uint64_t txn_handle = 0;
    uint64_t reserved1 = 0;
    uint32_t reserved2 = 0;
    uint8_t  flags[3] = { 1, 0, 1 };
    uint32_t expected_txn;
    uint32_t response_txn;
    struct nv_device_id_cache_entry *cache_entry;

    /* -------------------------------------------------------------------------
     * Step 1: Read NV item from EFS
     * -------------------------------------------------------------------------
     * First get the size of the NV item, then read it into a buffer.
     */
    nv_size = nv_item_get_size(NV_ITEM_DEVICE_ID);
    status = nv_item_read(NV_ITEM_DEVICE_ID, 0, nv_data, nv_size, slot);

    /* Log the read status via DIAG */
    diag_log(DIAG_LOG_NV_READ_STATUS, status);

    if (status != 0) {
        /* NV read failed — nothing more to do */
        return;
    }

    /* -------------------------------------------------------------------------
     * Step 2: Prepare and send QMI notification
     * -------------------------------------------------------------------------
     * Copy the NV data into the QMI request buffer, then copy a template
     * from global data into the response buffer area.
     */
    fw_memcpy(qmi_req, nv_data, NV_ITEM_BUFFER_SIZE);
    fw_memcpy(qmi_resp, qmi_request_template, NV_ITEM_BUFFER_SIZE);

    /*
     * Call the QMI dispatch function to send the notification.
     * Parameters reconstructed from the decompiled call:
     *   FUN_c0595a0c(auStack_158, 0x80, &local_c8, auStack_1df, 0x80,
     *                &local_15f, 3, 0x15)
     *
     *   qmi_req, 0x80          — request buffer + length (param_1, param_2)
     *   &txn_handle            — transaction handle (param_3)
     *   qmi_resp, 0x80         — response buffer + length (param_4, param_5)
     *   flags                  — flags structure (param_6)
     *   3                      — flags length / scalar (param_7)
     *   0x15 (21)              — message ID for DIAG logging (param_8)
     *
     * Note: The QMI service ID (3) and message type (2) are hardcoded
     * inside qmi_dispatch, not passed as parameters.
     */
    dispatch_result = qmi_dispatch(qmi_req, NV_ITEM_BUFFER_SIZE,
                                   &txn_handle,
                                   qmi_resp, NV_ITEM_BUFFER_SIZE,
                                   flags, 3,
                                   QMI_MSG_ID_NOTIFY);

    if (dispatch_result != 0) {
        /* QMI dispatch failed */
        diag_log(DIAG_LOG_QMI_FAIL_READ);
        return;
    }

    /* -------------------------------------------------------------------------
     * Step 3: Process QMI response and verify transaction
     * -------------------------------------------------------------------------
     */
    qmi_process_response(&txn_handle, QMI_MSG_ID_NOTIFY);

    expected_txn = qmi_get_expected_txn();

    /*
     * Verify the response transaction ID matches the expected value.
     * The decompiled code extracts a 32-bit value from the txn_handle
     * structure at offset 2 (CONCAT22 of two 16-bit values).
     */
    response_txn = (uint32_t)(txn_handle & 0xffffffff);

    if (response_txn != expected_txn) {
        /* Transaction ID mismatch — response verification failed */
        diag_log(DIAG_LOG_VERIFY_FAIL);
        return;
    }

    /* -------------------------------------------------------------------------
     * Step 4: Parse BCD digits from response data
     * -------------------------------------------------------------------------
     * Copy 15 bytes from offset 6 of the transaction handle area.
     * These are the ASCII digit characters to be BCD-encoded.
     */
    fw_memcpy(bcd_source, (uint8_t *)&txn_handle + 6, BCD_DIGIT_COUNT);

    /* Get pointer to this slot's cache entry */
    cache_entry = (struct nv_device_id_cache_entry *)
                  &nv_device_id_cache[slot * CACHE_ENTRY_SIZE];

    /* Initialize cache entry header */
    cache_entry->length = 8;
    cache_entry->flags  = 0;

    /* Parse ASCII digits into packed BCD */
    if (!parse_bcd_digits(bcd_source, BCD_DIGIT_COUNT,
                          cache_entry->bcd_data, BCD_PACKED_SIZE)) {
        /* Invalid digit encountered — abort without setting valid flag */
        return;
    }

    /* -------------------------------------------------------------------------
     * Step 5: Mark slot as valid
     * -------------------------------------------------------------------------
     */
    nv_device_id_valid[slot] = 1;
}

/* ============================================================================
 * End of clean-room reconstruction
 * ============================================================================
 *
 * Summary of reconstruction decisions:
 *
 * 1. Function name "nv_read_device_id" chosen based on:
 *    - NV item 0xc356 access pattern
 *    - BCD digit parsing consistent with IMEI/device ID format
 *    - Per-slot caching consistent with multi-SIM devices
 *
 * 2. The BCD parsing loop starts at index 1 (not 0) as observed in the
 *    decompiled output. The first byte may be a type/prefix identifier.
 *
 * 3. The QMI dispatch is called with service_id=3 (possibly WDS) and
 *    msg_id=0x15 (21). The exact service/message semantics are not
 *    fully determined from the available binary analysis.
 *
 * 4. Error handling uses DIAG logging rather than return codes, consistent
 *    with the void return type in the decompiled output.
 *
 * 5. All external function signatures are inferred from call sites and
 *    may not exactly match the original firmware's internal APIs.
 *
 * ============================================================================
 */
