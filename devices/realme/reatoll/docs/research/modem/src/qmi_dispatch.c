/*
 * ============================================================================
 * qmi_dispatch.c — Clean-room reconstruction of modem QMI dispatch function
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
 *   - Original function VA: 0xc0595a0c (Hexagon virtual address)
 *   - Segment: modem.b11 (physical 0x864ad000, size 0x1f5000)
 *   - Decompilation: Ghidra (reference/decomp_c0595a0c.c)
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

/* QMI client handle type (inferred — opaque pointer/handle) */
typedef uint32_t qmi_client_handle_t;

/* QMI service ID — hardcoded as literal 3 in all FUN_c053a808/FUN_c053aaf0
 * calls within the decompiled function */
#define QMI_SERVICE_ID              3

/* QMI connection parameter IDs observed in the decompiled function.
 * These are set via qmi_client_set_param() before sending a message. */
#define QMI_PARAM_CONNECTION_0     0x0000
#define QMI_PARAM_CONNECTION_2     0x0002
#define QMI_PARAM_RESPONSE_BUFFER  0x1004
#define QMI_PARAM_FLAGS            0x1006

/* QMI message type passed to qmi_client_send_msg (hardcoded literal 2) */
#define QMI_MSG_TYPE               2

/* Return codes observed in the decompiled function */
#define QMI_DISPATCH_SUCCESS            0
#define QMI_DISPATCH_INVALID_PARAM      1
#define QMI_DISPATCH_SEND_FAILED        2
#define QMI_DISPATCH_CONFIG_FAILED      4

/* DIAG log codes observed in the decompiled function */
#define DIAG_LOG_HANDLE_ALLOC_FAIL   0xf8000280
#define DIAG_LOG_PARAM0_FAIL         0xf8000288
#define DIAG_LOG_PARAM2_FAIL         0xf8000290
#define DIAG_LOG_PARAM1004_FAIL      0xf8000298
#define DIAG_LOG_PARAM1006_FAIL      0xf80002a0
#define DIAG_LOG_SEND_RESULT         0xf80002a8
#define DIAG_LOG_SEND_FAIL           0xf80002b0

/* ============================================================================
 * Inferred data structures
 * ============================================================================ */

/*
 * QMI client connection context.
 *
 * The decompiled function allocates a 48-byte structure (12 dwords)
 * on the stack and passes it to the QMI client library functions.
 * The layout is reconstructed from access patterns.
 */
struct qmi_client_context {
    uint32_t handle;         /* +0x00: client handle (from alloc) */
    uint32_t reserved0;      /* +0x04 */
    uint32_t reserved1;      /* +0x08 */
    uint32_t reserved2;      /* +0x0c */
    uint32_t resp_buf_ptr;   /* +0x10: response buffer pointer (param_4) */
    uint32_t resp_buf_len;   /* +0x14: response buffer length (param_5 low 16) */
    uint32_t flags_ptr;      /* +0x18: flags structure pointer (param_6) */
    uint32_t flags_len;      /* +0x1c: flags length (param_7 low 16) */
    uint32_t reserved3;      /* +0x20 */
    uint32_t reserved4;      /* +0x24 */
    uint32_t reserved5;      /* +0x28 */
    uint32_t state;          /* +0x2c: state flags (byte set to 1) */
};

/* ============================================================================
 * External function declarations (inferred from decompilation)
 *
 * These represent the modem's internal QMI client library.
 * Function signatures are reconstructed from call sites.
 * ============================================================================ */

/*
 * qmi_client_init - Allocate and initialize a QMI client handle
 *
 * @ctx:     Pointer to client context structure (48 bytes)
 * @service: QMI service ID (literal 3 in decompiled code)
 *
 * Returns: 0 on success, non-zero on failure
 *
 * Original: thunk_FUN_c0546cec / FUN_c0546cec
 */
extern int qmi_client_init(struct qmi_client_context *ctx, uint32_t service);

/*
 * qmi_client_release - Release a QMI client handle
 *
 * @ctx: Pointer to client context structure
 *
 * Original: thunk_FUN_c0546df4 / FUN_c0546df4
 */
extern void qmi_client_release(struct qmi_client_context *ctx);

/*
 * qmi_client_set_param - Set a connection parameter on the QMI client
 *
 * @handle:  QMI client handle
 * @service: QMI service ID (literal 3 in decompiled code)
 * @param:   Parameter ID (0, 2, 0x1004, 0x1006 observed)
 * @value:   Pointer to parameter value
 *
 * Returns: 0 on success, non-zero on failure
 *
 * Original: FUN_c053a808
 */
extern int qmi_client_set_param(qmi_client_handle_t handle,
                                uint32_t service,
                                uint32_t param,
                                void *value);

/*
 * qmi_client_send_msg - Send a QMI message
 *
 * @handle:  QMI client handle
 * @service: QMI service ID (literal 3 in decompiled code)
 * @msg_type: Message type (literal 2 in decompiled code)
 * @buf:     Message buffer (param_1 from caller)
 *
 * Returns: 0 on success, non-zero on failure
 *
 * Original: FUN_c053aaf0
 */
extern int qmi_client_send_msg(qmi_client_handle_t handle,
                               uint32_t service,
                               uint32_t msg_type,
                               void *buf);

/* DIAG logging function */
extern void diag_log(uint32_t log_code, ...);

/* ============================================================================
 * Main function: QMI message dispatch
 * ============================================================================ */

/*
 * qmi_dispatch - Dispatch a QMI message through the internal client library
 *
 * @req_buf:    Request message buffer          (param_1)
 * @req_len:    Request buffer length           (param_2)
 * @txn_handle: Transaction handle / output      (param_3)
 * @resp_buf:   Response buffer                  (param_4)
 * @resp_len:   Response buffer length           (param_5)
 * @flags:      Flags structure pointer          (param_6)
 * @flags_len:  Flags length / scalar value      (param_7)
 * @msg_id:     Message ID for DIAG logging      (param_8)
 *
 * This function performs the following sequence:
 *   1. Validate all pointer parameters are non-NULL
 *   2. Initialize a QMI client context (service ID hardcoded to 3)
 *   3. Set connection parameters (0, 2, 0x1004, 0x1006)
 *   4. Send the QMI message (msg_type hardcoded to 2)
 *   5. Release the client context
 *
 * Note: The QMI service ID (3) and message type (2) are hardcoded
 * literals inside the original function, not passed as parameters.
 * The msg_id parameter (param_8) is used only for DIAG logging.
 *
 * Return:
 *   0 — Success (message sent, client released)
 *   1 — Invalid parameter (NULL pointer detected)
 *   2 — Send failed
 *   4 — Client configuration failed (init or set_param error)
 *
 * Original VA: 0xc0595a0c
 * Original decompiled name: FUN_c0595a0c
 * Original signature: FUN_c0595a0c(int, undefined4, int, int, int, int, int, undefined2)
 */
uint32_t qmi_dispatch(void     *req_buf,
                      uint32_t  req_len,
                      void     *txn_handle,
                      void     *resp_buf,
                      uint32_t  resp_len,
                      void     *flags,
                      uint32_t  flags_len,
                      uint16_t  msg_id)
{
    struct qmi_client_context ctx;
    uint32_t result = QMI_DISPATCH_INVALID_PARAM;
    int      status;
    uint8_t  state_flag = 1;
    uint32_t param_value;

    /* -------------------------------------------------------------------------
     * Step 1: Validate all required parameters are non-NULL
     * -------------------------------------------------------------------------
     * The decompiled code checks:
     *   param_1 (req_buf), param_3 (txn_handle), param_4 (resp_buf),
     *   param_5 (resp_len), param_6 (flags), param_7 (flags_len)
     *
     * Note: param_2 (req_len) and param_8 (msg_id) are NOT validated.
     * The decompiled code treats param_5 and param_7 as pointers for
     * validation but uses them as scalar lengths later. This may be a
     * Ghidra artifact — the reconstruction validates them as non-zero.
     */
    if (req_buf == NULL || txn_handle == NULL || resp_buf == NULL ||
        resp_len == 0 || flags == NULL || flags_len == 0) {
        return QMI_DISPATCH_INVALID_PARAM;
    }

    /* -------------------------------------------------------------------------
     * Step 2: Initialize the client context structure
     * -------------------------------------------------------------------------
     * The decompiled code zeroes 12 dwords (48 bytes) on the stack.
     */
    memset(&ctx, 0, sizeof(ctx));

    /* -------------------------------------------------------------------------
     * Step 3: Allocate QMI client handle
     * -------------------------------------------------------------------------
     * Original: thunk_FUN_c0546cec(local_2c, 3)
     * Service ID 3 is a hardcoded literal.
     */
    status = qmi_client_init(&ctx, QMI_SERVICE_ID);
    if (status != 0) {
        diag_log(DIAG_LOG_HANDLE_ALLOC_FAIL, 0, 0, 0);
        return QMI_DISPATCH_INVALID_PARAM;
    }

    /* -------------------------------------------------------------------------
     * Step 4: Set connection parameter 0
     * -------------------------------------------------------------------------
     * The decompiled code sets a byte value of 1 at context offset 0x2c,
     * then passes a pointer to the context as the parameter value.
     * Original: FUN_c053a808(handle, 3, 0, &local_50)
     */
    ctx.state = state_flag;
    status = qmi_client_set_param(ctx.handle, QMI_SERVICE_ID,
                                  QMI_PARAM_CONNECTION_0,
                                  &ctx.state);
    if (status != 0) {
        diag_log(DIAG_LOG_PARAM0_FAIL, 0, 0, 0);
        result = QMI_DISPATCH_CONFIG_FAILED;
        goto cleanup;
    }

    /* -------------------------------------------------------------------------
     * Step 5: Set connection parameter 2
     * -------------------------------------------------------------------------
     * The decompiled code shifts a value left by 8 bits before passing.
     * Original: local_50 = (uint)local_50._1_3_ << 8
     *           FUN_c053a808(handle, 3, 2, &local_50)
     */
    param_value = ((uint32_t)(ctx.state & 0xffffff00)) << 8;
    status = qmi_client_set_param(ctx.handle, QMI_SERVICE_ID,
                                  QMI_PARAM_CONNECTION_2,
                                  &param_value);
    if (status != 0) {
        diag_log(DIAG_LOG_PARAM2_FAIL, 0, 0, 0);
        result = QMI_DISPATCH_CONFIG_FAILED;
        goto cleanup;
    }

    /* -------------------------------------------------------------------------
     * Step 6: Set response buffer parameter (0x1004)
     * -------------------------------------------------------------------------
     * The decompiled code sets:
     *   - A 16-bit length at context+0x16 (from param_5 = resp_len)
     *   - A 32-bit pointer at context+0x10 (from param_4 = resp_buf)
     * Original: uStack_4c = CONCAT22(uStack_4c._2_2_, (short)param_5)
     *           local_50 = param_4
     *           FUN_c053a808(handle, 3, 0x1004, &local_50)
     */
    ctx.resp_buf_ptr = (uint32_t)(uintptr_t)resp_buf;
    ctx.resp_buf_len = resp_len & 0xffff;

    status = qmi_client_set_param(ctx.handle, QMI_SERVICE_ID,
                                  QMI_PARAM_RESPONSE_BUFFER,
                                  &ctx.resp_buf_ptr);
    if (status != 0) {
        diag_log(DIAG_LOG_PARAM1004_FAIL, 0, 0, 0);
        result = QMI_DISPATCH_CONFIG_FAILED;
        goto cleanup;
    }

    /* -------------------------------------------------------------------------
     * Step 7: Set flags parameter (0x1006)
     * -------------------------------------------------------------------------
     * The decompiled code sets:
     *   - A 16-bit length at context+0x1e (from param_7 = flags_len)
     *   - A 32-bit pointer at context+0x18 (from param_6 = flags)
     * Original: local_40 = CONCAT22(local_40._2_2_, (short)param_7)
     *           iStack_44 = param_6
     *           FUN_c053a808(handle, 3, 0x1006, &local_50)
     */
    ctx.flags_ptr = (uint32_t)(uintptr_t)flags;
    ctx.flags_len = flags_len & 0xffff;

    status = qmi_client_set_param(ctx.handle, QMI_SERVICE_ID,
                                  QMI_PARAM_FLAGS,
                                  &ctx.flags_ptr);
    if (status != 0) {
        diag_log(DIAG_LOG_PARAM1006_FAIL, 0, 0, 0);
        result = QMI_DISPATCH_CONFIG_FAILED;
        goto cleanup;
    }

    /* -------------------------------------------------------------------------
     * Step 8: Send the QMI message
     * -------------------------------------------------------------------------
     * Original: FUN_c053aaf0(handle, 3, 2, param_1)
     * Service ID 3 and message type 2 are hardcoded literals.
     * The request buffer (param_1) is passed as the message data.
     */
    status = qmi_client_send_msg(ctx.handle, QMI_SERVICE_ID,
                                 QMI_MSG_TYPE, req_buf);

    /* Log the send result with the message ID (param_8) */
    diag_log(DIAG_LOG_SEND_RESULT, msg_id, status, 0);

    if (status != 0) {
        /* Send failed */
        diag_log(DIAG_LOG_SEND_FAIL, 0, 0, 0);
        result = QMI_DISPATCH_SEND_FAILED;
        goto cleanup;
    }

    /* -------------------------------------------------------------------------
     * Step 9: Success
     * -------------------------------------------------------------------------
     */
    result = QMI_DISPATCH_SUCCESS;

cleanup:
    /* -------------------------------------------------------------------------
     * Release the QMI client handle
     * -------------------------------------------------------------------------
     * Original: thunk_FUN_c0546df4(local_2c)
     *
     * Note: The decompiled code calls release on some error paths but not
     * all. The reconstruction releases on all paths after successful init
     * for correctness. The original may have a resource leak on certain
     * error paths (specifically, the param_1006 failure path does not
     * appear to release in the decompiled output).
     */
    qmi_client_release(&ctx);

    return result;
}

/* ============================================================================
 * End of clean-room reconstruction
 * ============================================================================
 *
 * Summary of reconstruction decisions:
 *
 * 1. Function name "qmi_dispatch" chosen based on:
 *    - The function's role as an internal QMI message dispatcher
 *    - Its use by both nv_read.c and nv_write.c for QMI communication
 *    - The parameter validation and client lifecycle management pattern
 *
 * 2. The function has exactly 8 parameters, matching the decompiled
 *    signature: FUN_c0595a0c(int, undefined4, int, int, int, int, int, undefined2)
 *
 * 3. The QMI service ID (3) and message type (2) are hardcoded literals
 *    inside the original function, visible in the FUN_c053a808 and
 *    FUN_c053aaf0 call sites. They are NOT passed as parameters.
 *
 * 4. The msg_id parameter (param_8, observed value 0x15 = 21) is used
 *    ONLY for DIAG logging (FUN_c056e004 call), not for the actual
 *    QMI message send. The actual send uses hardcoded msg_type=2.
 *
 * 5. The QMI client library functions (qmi_client_init, qmi_client_set_param,
 *    qmi_client_send_msg, qmi_client_release) are inferred names for the
 *    functions at VAs 0xc0546cec, 0xc053a808, 0xc053aaf0, 0xc0546df4.
 *
 * 6. The connection parameter IDs (0, 2, 0x1004, 0x1006) are taken directly
 *    from the decompiled code. Their exact semantics are not fully determined:
 *    - Param 0: May be a "connection active" or "client state" flag
 *    - Param 2: May be a protocol version or encoding format
 *    - Param 0x1004: Response buffer registration (pointer + length)
 *    - Param 0x1006: Flags/options registration (pointer + length)
 *
 * 7. The 48-byte context structure layout is reconstructed from stack
 *    offset access patterns in the decompiled output. Field names are
 *    descriptive inferences, not confirmed identities.
 *
 * 8. This function is called by both nv_read_device_id() and
 *    nv_write_device_id() with identical parameter patterns:
 *      qmi_dispatch(req_buf, 128, &txn_handle, resp_buf, 128, flags, 3, 0x15)
 *
 * ============================================================================
 */
