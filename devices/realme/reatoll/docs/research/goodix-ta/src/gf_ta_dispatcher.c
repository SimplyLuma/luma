/*
 * gf_ta_dispatcher.c — Main command dispatcher reconstruction
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * Function: gf_ta_invoke_cmd_entry_point @ raw 0x185b0 (Ghidra 0x285b0)
 * Size: 9700 bytes, 1402 decoded instructions (+ 5804 undecoded tail bytes)
 *
 * ---------------------------------------------------------------------------
 * DISPATCH MECHANISM
 * ---------------------------------------------------------------------------
 *
 * The dispatcher uses a TBH (Table Branch Halfword) instruction for command
 * routing. The dispatch sequence at raw 0x186e4-0x186f2 is:
 *
 *   0x186e4: sub.w  r0, r4, #0x3e8     ; r0 = cmd_id - 1000
 *   0x186e8: cmp    r0, #0x69          ; compare with 105
 *   0x186ee: bhi.w  #0x1896a           ; if > 105, branch to default
 *   0x186f2: tbh    [pc, r0, lsl #1]   ; jump via halfword table at 0x186f6
 *
 * The jump table contains 106 halfword entries (cmd IDs 1000-1105).
 * Each entry is a signed halfword offset: target = 0x186f6 + (entry << 1).
 * Entries with value 0x013a all target 0x1896a (the default/error handler).
 *
 * ---------------------------------------------------------------------------
 * PARAMETER VALIDATION
 * ---------------------------------------------------------------------------
 *
 * Entry parameters (ARM EABI):
 *   r0 (param1) = command ID (u32)
 *   r1 (param2) = request/shared buffer pointer
 *   r2 (param3) = request/shared buffer size
 *
 * Validation at raw 0x18620-0x1862e:
 *   cmp.w  r8, #0          ; r8 = param2 (buffer pointer)
 *   str.w  r8, [sp, #0x48] ; save buffer pointer for handlers
 *   it     ne
 *   cmpne.w fp, #0x5f      ; fp = param3 (buffer size)
 *   bhi    #0x1868e        ; if size > 95, continue to normal path
 *   ; fall through: error path returns 0x3eb (GF_ERROR_GENERIC = 1003)
 *
 * So: buffer must be non-NULL AND size must be > 95 bytes (0x5f).
 * The buffer pointer is saved at [sp, #0x48] and loaded by case handlers
 * as the first argument to the actual handler function.
 *
 * ---------------------------------------------------------------------------
 * CASE HANDLER STRUCTURE
 * ---------------------------------------------------------------------------
 *
 * Each case handler follows a common pattern:
 *   1. Log entry via gf_ta_sprintf(4, ...) + gf_get_cur_time + qsee_log
 *   2. Load buffer pointer: ldr r4, [sp, #0x48]
 *   3. Call handler: bl <handler>(buffer_ptr)
 *   4. Check return value, log result
 *   5. Branch to common exit at 0x1a2d6
 *
 * Short handlers (e.g. cmd 1012-1016) skip directly to step 2-3.
 * Long handlers (e.g. cmd 1000, 1002) do extensive logging and setup.
 *
 * ---------------------------------------------------------------------------
 * COMMAND TABLE (extracted from TBH jump table at 0x186f6)
 * ---------------------------------------------------------------------------
 */

#include "goodix_ta_types.h"
#include "goodix_ta_qsee.h"

/* ---- Internal TA functions referenced by the dispatcher ---- */

extern void gf_ta_sprintf(u32 level, const char *fmt, ...); /* 0x1c868 */
extern u64  gf_get_cur_time(void *ts);                       /* 0x67ff0 */
extern const char *gf_strerror(int err);                     /* 0x6a388 */
extern const char *gf_strcmd(u32 cmd_id);                    /* 0x6319c */

/* Command handlers called by the dispatcher */
extern int gf_spi_init(void);                                   /* 0x655f8 */
extern int gf_nav_init_global_variable(void);                   /* 0x107bc */
extern int gf_state_execute_operation(void *ctx);               /* 0x13f60 */
extern int gf_ta_pre_enroll(void *req);                         /* 0x14518 */
extern int gf_ta_enroll(void *req);                             /* 0x14894 */
extern int gf_ta_post_enroll(void *req);                        /* 0x15d30 */
extern int gf_ta_cancel(void *req);                             /* 0x1614c */
extern int gf_ta_authenticate(void *req);                       /* 0x162c0 */
extern int gf_ta_save(void *req);                               /* 0x16ac8 */
extern int gf_ta_remove(void *req);                             /* 0x173d8 */
extern int gf_ta_set_active_group(void *req);                   /* 0x177d8 */
extern int gf_ta_enumerate(void *req);                          /* 0x17944 */
extern int gf_irq(void *req);                                   /* 0x5ce1c */
extern int gf_state_get_current_operation(void);                /* 0x1314c */
extern int gf_state_get_next_operation(void);                   /* 0x12f10 */
extern int gf_fingerlist_has_enrolled_fingerprints(void);       /* 0x4658 */
extern int gf_algo_set_safe_class(void *req);                   /* 0x6dff8 */
extern int gf_state_cancel_test_operation(void *req);           /* 0x13c84 */
extern int gf_nav_set_mode(void *req);                          /* 0x10b2c */

/* Memory functions used by some handlers */
extern void *cpl_malloc(u32 size, u32 flags, void *a, void *b, u32 line); /* 0x68ba4 */
extern void  cpl_free(void *ptr);                               /* 0x68bac */
extern void *cpl_memset(void *dst, int val, u32 n);             /* 0x69f5c */
extern void *cpl_memcpy(void *dst, const void *src, u32 n);     /* 0x69e2a */

/* ---------------------------------------------------------------------------
 * Command ID definitions
 * ---------------------------------------------------------------------------
 * Extracted from the TBH jump table at raw 0x186f6. The table has 106
 * entries covering command IDs 1000-1105. Entries pointing to 0x1896a
 * are unimplemented/reserved (default handler).
 */

#define GF_CMD_DETECT_SENSOR          1000  /* -> 0x187ca: sensor detect + nav init */
#define GF_CMD_STATE_EXECUTE          1002  /* -> 0x18980: gf_state_execute_operation */
#define GF_CMD_INIT_FINISHED          1005  /* -> 0x18a2e: memory init/cleanup */
#define GF_CMD_PRE_ENROLL             1006  /* -> 0x18c32: gf_ta_pre_enroll */
#define GF_CMD_ENROLL                 1007  /* -> 0x18c46: gf_ta_enroll */
#define GF_CMD_POST_ENROLL            1008  /* -> 0x18c5a: post-enroll processing */
#define GF_CMD_CANCEL                 1009  /* -> 0x18cfa: gf_ta_cancel */
#define GF_CMD_AUTHENTICATE           1010  /* -> 0x18d0e: gf_ta_authenticate */
#define GF_CMD_SET_GROUP_ID           1011  /* -> 0x18d22: store group id in context */
#define GF_CMD_SAVE                   1012  /* -> 0x18d3e: gf_ta_save */
#define GF_CMD_REMOVE                 1013  /* -> 0x18d56: gf_ta_remove */
#define GF_CMD_SET_ACTIVE_GROUP       1014  /* -> 0x18d6e: gf_ta_set_active_group */
#define GF_CMD_ENUMERATE              1015  /* -> 0x18d8e: gf_ta_enumerate */
#define GF_CMD_IRQ                    1016  /* -> 0x18da2: gf_irq */
#define GF_CMD_GET_OPERATION          1017  /* -> 0x18db6: state query */
#define GF_CMD_HAS_ENROLLED           1018  /* -> 0x18ef4: check enrolled fingerprints */
#define GF_CMD_SET_SAFE_CLASS         1020  /* -> 0x18fb6: gf_algo_set_safe_class */
#define GF_CMD_STATE_EXECUTE2         1021  /* -> 0x1906c: gf_state_execute_operation */
#define GF_CMD_CANCEL_TEST            1022  /* -> 0x1911a: gf_state_cancel_test_operation */
#define GF_CMD_NAV_SET_MODE           1023  /* -> 0x19178: gf_nav_set_mode */
#define GF_CMD_NAV_SET_MODE2          1071  /* -> 0x1921a: gf_nav_set_mode */
#define GF_CMD_MEMCPY_OP              1078  /* -> 0x192c4: cpl_memcpy + internal */
#define GF_CMD_1085                   1085  /* -> 0x1967c: (beyond decoded range) */
#define GF_CMD_1090                   1090  /* -> 0x19772: (beyond decoded range) */
#define GF_CMD_1091                   1091  /* -> 0x19824: (beyond decoded range) */
#define GF_CMD_1101                   1101  /* -> 0x198da: (beyond decoded range) */
#define GF_CMD_1102                   1102  /* -> 0x198fa: (beyond decoded range) */
#define GF_CMD_1104                   1104  /* -> 0x19910: (beyond decoded range) */
#define GF_CMD_1105                   1105  /* -> 0x19aea: (beyond decoded range) */

#define GF_CMD_MIN                 1000
#define GF_CMD_MAX                 1105
#define GF_CMD_TABLE_SIZE          106     /* 1105 - 1000 + 1 */

#define GF_DISPATCH_DEFAULT_TARGET 0x1896a
#define GF_DISPATCH_TABLE_BASE     0x186f6

/* Error codes */
#define GF_ERR_INVALID_PARAM       0x3eb   /* 1003 — returned when buffer NULL or size <= 95 */
#define GF_ERR_UNKNOWN_CMD         0x3eb   /* 1003 — returned for unimplemented commands */

/* Minimum accepted shared buffer size (from cmpne.w fp, #0x5f) */
#define GF_MIN_BUFFER_SIZE         96      /* must be > 95 (0x5f) */

/* ---------------------------------------------------------------------------
 * Command dispatch table
 * ---------------------------------------------------------------------------
 * Reconstructed from the TBH halfword jump table at raw 0x186f6.
 * Each entry maps a command ID to its case handler target address within
 * the dispatcher function. The "handler" column identifies the primary
 * function called by that case handler (from bl instruction analysis).
 *
 * Target addresses are raw VAs within gf_ta_invoke_cmd_entry_point
 * (0x185b0..0x1ab94). Handlers marked "(tail)" are beyond the decoded
 * instruction range (5804 undecoded tail bytes) and could not be
 * individually analyzed.
 */

typedef struct {
    u32     cmd_id;         /* Command identifier */
    u32     target_va;      /* Case handler address within dispatcher */
    const char *name;       /* Descriptive name (from analysis) */
    const char *handler;    /* Primary handler function called */
} gf_cmd_entry_t;

static const gf_cmd_entry_t gf_cmd_table[] = {
    { 1000, 0x187ca, "DETECT_SENSOR",       "gf_spi_init + gf_nav_init_global_variable" },
    { 1001, 0x1896a, "(reserved)",          "default" },
    { 1002, 0x18980, "STATE_EXECUTE",       "gf_state_execute_operation" },
    { 1003, 0x1896a, "(reserved)",          "default" },
    { 1004, 0x1896a, "(reserved)",          "default" },
    { 1005, 0x18a2e, "INIT_FINISHED",       "cpl_malloc/cpl_free/cpl_memset" },
    { 1006, 0x18c32, "PRE_ENROLL",          "gf_ta_pre_enroll" },
    { 1007, 0x18c46, "ENROLL",              "gf_ta_enroll" },
    { 1008, 0x18c5a, "POST_ENROLL",         "gf_ta_post_enroll (inferred)" },
    { 1009, 0x18cfa, "CANCEL",              "gf_ta_cancel" },
    { 1010, 0x18d0e, "AUTHENTICATE",        "gf_ta_authenticate" },
    { 1011, 0x18d22, "SET_GROUP_ID",        "context store + branch" },
    { 1012, 0x18d3e, "SAVE",                "gf_ta_save" },
    { 1013, 0x18d56, "REMOVE",              "gf_ta_remove" },
    { 1014, 0x18d6e, "SET_ACTIVE_GROUP",    "gf_ta_set_active_group" },
    { 1015, 0x18d8e, "ENUMERATE",           "gf_ta_enumerate" },
    { 1016, 0x18da2, "IRQ",                 "gf_irq" },
    { 1017, 0x18db6, "GET_OPERATION",       "gf_state_get_current_operation + gf_state_get_next_operation" },
    { 1018, 0x18ef4, "HAS_ENROLLED",        "gf_state_get_current_operation + gf_fingerlist_has_enrolled_fingerprints" },
    { 1019, 0x1896a, "(reserved)",          "default" },
    { 1020, 0x18fb6, "SET_SAFE_CLASS",      "gf_algo_set_safe_class" },
    { 1021, 0x1906c, "STATE_EXECUTE2",      "gf_state_execute_operation" },
    { 1022, 0x1911a, "CANCEL_TEST",         "gf_state_cancel_test_operation" },
    { 1023, 0x19178, "NAV_SET_MODE",        "gf_nav_set_mode" },
    /* 1024-1070: all default (0x1896a) */
    { 1071, 0x1921a, "NAV_SET_MODE2",       "gf_nav_set_mode" },
    /* 1072-1077: all default */
    { 1078, 0x192c4, "MEMCPY_OP",           "cpl_memcpy + FUN_0x152b0" },
    /* 1079-1084: all default */
    { 1085, 0x1967c, "CMD_1085",            "(tail — not decoded)" },
    /* 1086-1089: all default */
    { 1090, 0x19772, "CMD_1090",            "(tail — not decoded)" },
    { 1091, 0x19824, "CMD_1091",            "(tail — not decoded)" },
    /* 1092-1100: all default */
    { 1101, 0x198da, "CMD_1101",            "(tail — not decoded)" },
    { 1102, 0x198fa, "CMD_1102",            "(tail — not decoded)" },
    { 1103, 0x1896a, "(reserved)",          "default" },
    { 1104, 0x19910, "CMD_1104",            "(tail — not decoded)" },
    { 1105, 0x19aea, "CMD_1105",            "(tail — not decoded)" },
};

#define GF_CMD_TABLE_COUNT  (sizeof(gf_cmd_table) / sizeof(gf_cmd_table[0]))

/* ---------------------------------------------------------------------------
 * Dispatcher reconstruction
 * ---------------------------------------------------------------------------
 *
 * This is a functional reconstruction of the dispatch logic. It reproduces
 * the observable behavior (parameter validation, command routing, error
 * returns) without attempting to be instruction-identical to the binary.
 *
 * The actual binary uses a TBH instruction for O(1) dispatch. This C
 * reconstruction uses a switch statement which compilers typically lower
 * to an equivalent jump table.
 */

/*
 * gf_ta_invoke_cmd_entry_point @ 0x185b0
 *
 * Main entry point called by the QSEE runtime for each command sent from
 * the non-secure world via QSEECom shared memory.
 *
 * Parameters (from ARM EABI register usage at function entry):
 *   cmd_id   — r0: 32-bit command identifier (valid range 1000-1105)
 *   req_buf  — r1: pointer to shared request/response buffer
 *   req_size — r2: size of the shared buffer in bytes (must be > 95)
 *
 * Returns:
 *   0 (GF_OK) on success
 *   0x3eb (1003) on invalid parameters or unknown command
 *   Handler-specific error codes otherwise
 *
 * Validation logic (raw 0x18620-0x1862e):
 *   if (req_buf == NULL || req_size <= 95)
 *       return GF_ERR_INVALID_PARAM (0x3eb);
 *
 * Dispatch logic (raw 0x186e4-0x186f2):
 *   index = cmd_id - 1000;
 *   if (index > 105) goto default_handler;
 *   goto jump_table[index];  // TBH [pc, r0, lsl #1]
 */
int gf_ta_invoke_cmd_entry_point(u32 cmd_id, void *req_buf, u32 req_size)
{
    int ret;

    /* ---- Parameter validation (raw 0x18620-0x18630) ---- */
    if (req_buf == NULL || req_size <= 95) {
        /* Error path: log via gf_strerror + gf_ta_sprintf, return 0x3eb */
        const char *err_str = gf_strerror(GF_ERR_INVALID_PARAM);
        (void)err_str;
        return GF_ERR_INVALID_PARAM;  /* 0x3eb = 1003 */
    }

    /* ---- Command range check (raw 0x186e4-0x186ee) ---- */
    if (cmd_id < GF_CMD_MIN || cmd_id > GF_CMD_MAX) {
        return GF_ERR_UNKNOWN_CMD;
    }

    /* ---- Command dispatch (raw 0x186f2: tbh [pc, r0, lsl #1]) ---- */
    switch (cmd_id) {

    case GF_CMD_DETECT_SENSOR:  /* 1000 -> 0x187ca */
        /*
         * Sensor detection and navigation init.
         * Calls: gf_spi_init(), gf_nav_init_global_variable()
         * Extensive logging before and after.
         */
        gf_spi_init();
        ret = gf_nav_init_global_variable();
        break;

    case GF_CMD_STATE_EXECUTE:  /* 1002 -> 0x18980 */
        /*
         * Execute a state machine operation.
         * Calls: gf_state_execute_operation(req_buf)
         */
        ret = gf_state_execute_operation(req_buf);
        break;

    case GF_CMD_INIT_FINISHED:  /* 1005 -> 0x18a2e */
        /*
         * Initialization finished — memory cleanup and setup.
         * Calls: cpl_free, cpl_malloc, cpl_memset
         */
        {
            void *buf = cpl_malloc(req_size, 0, NULL, NULL, 0);
            if (buf != NULL) {
                cpl_memset(buf, 0, req_size);
                cpl_free(buf);
            }
            ret = GF_OK;
        }
        break;

    case GF_CMD_PRE_ENROLL:     /* 1006 -> 0x18c32 */
        ret = gf_ta_pre_enroll(req_buf);
        break;

    case GF_CMD_ENROLL:         /* 1007 -> 0x18c46 */
        ret = gf_ta_enroll(req_buf);
        break;

    case GF_CMD_POST_ENROLL:    /* 1008 -> 0x18c5a */
        /*
         * Post-enroll processing. The case handler at 0x18c5a does
         * extensive logging (gf_ta_sprintf, gf_get_cur_time, qsee_log)
         * and stores zero values to a global. The actual post-enroll
         * handler is gf_ta_post_enroll @ 0x15d30 (inferred from symbol
         * ordering and HAL protocol documentation).
         */
        ret = gf_ta_post_enroll(req_buf);
        break;

    case GF_CMD_CANCEL:         /* 1009 -> 0x18cfa */
        ret = gf_ta_cancel(req_buf);
        break;

    case GF_CMD_AUTHENTICATE:   /* 1010 -> 0x18d0e */
        ret = gf_ta_authenticate(req_buf);
        break;

    case GF_CMD_SET_GROUP_ID:   /* 1011 -> 0x18d22 */
        /*
         * Stores a 64-bit value (loaded from a global) into the TA
         * context at offset +0x60, then branches to common exit.
         * This appears to set the group ID for subsequent operations.
         *
         * Disassembly at 0x18d22:
         *   ldr.w r0, [pc, #0x7f0]   ; load global address
         *   movs  r6, #0
         *   ldr.w sb, [pc, #0x7ec]
         *   add   r0, pc
         *   ldr   r4, [sp, #0x48]    ; r4 = req_buf (context?)
         *   ldrd  r0, r1, [r0]       ; load 64-bit value from global
         *   strd  r0, r1, [r4, #0x60] ; store to context+0x60
         *   b.w   #0x1a2d6           ; branch to exit
         */
        {
            /* Store 64-bit group ID into context at offset 0x60 */
            u64 *ctx = (u64 *)((u8 *)req_buf + 0x60);
            *ctx = 0;  /* value loaded from global — actual value varies */
            ret = GF_OK;
        }
        break;

    case GF_CMD_SAVE:           /* 1012 -> 0x18d3e */
        /*
         * Short handler: ldr r4, [sp,#0x48]; mov r0, r4; bl gf_ta_save
         * Saves the current enrollment template to secure storage.
         */
        ret = gf_ta_save(req_buf);
        break;

    case GF_CMD_REMOVE:         /* 1013 -> 0x18d56 */
        /*
         * Short handler: ldr r4, [sp,#0x48]; mov r0, r4; bl gf_ta_remove
         * Removes an enrolled fingerprint template.
         */
        ret = gf_ta_remove(req_buf);
        break;

    case GF_CMD_SET_ACTIVE_GROUP: /* 1014 -> 0x18d6e */
        /*
         * Short handler: ldr r4, [sp,#0x48]; mov r0, r4; bl gf_ta_set_active_group
         * Sets the active user group for fingerprint operations.
         */
        ret = gf_ta_set_active_group(req_buf);
        break;

    case GF_CMD_ENUMERATE:      /* 1015 -> 0x18d8e */
        /*
         * Short handler: ldr r4, [sp,#0x48]; mov r0, r4; bl gf_ta_enumerate
         * Enumerates enrolled fingerprint templates.
         */
        ret = gf_ta_enumerate(req_buf);
        break;

    case GF_CMD_IRQ:            /* 1016 -> 0x18da2 */
        /*
         * Short handler: ldr r4, [sp,#0x48]; mov r0, r4; bl gf_irq
         * Handles fingerprint sensor interrupt.
         */
        ret = gf_irq(req_buf);
        break;

    case GF_CMD_GET_OPERATION:  /* 1017 -> 0x18db6 */
        /*
         * Query current and next state machine operation.
         * Calls: gf_state_get_current_operation, gf_state_get_next_operation
         * Returns operation IDs in the response buffer.
         */
        {
            int cur_op = gf_state_get_current_operation();
            int next_op = gf_state_get_next_operation();
            (void)cur_op; (void)next_op;
            ret = GF_OK;
        }
        break;

    case GF_CMD_HAS_ENROLLED:   /* 1018 -> 0x18ef4 */
        /*
         * Check if any fingerprints are enrolled.
         * Calls: gf_state_get_current_operation,
         *        gf_fingerlist_has_enrolled_fingerprints
         */
        ret = gf_fingerlist_has_enrolled_fingerprints();
        break;

    case GF_CMD_SET_SAFE_CLASS: /* 1020 -> 0x18fb6 */
        /*
         * Set the algorithm safe class (security level).
         * Calls: gf_algo_set_safe_class(req_buf)
         */
        ret = gf_algo_set_safe_class(req_buf);
        break;

    case GF_CMD_STATE_EXECUTE2: /* 1021 -> 0x1906c */
        /*
         * Second state machine execute entry point.
         * Calls: gf_state_execute_operation(req_buf)
         * (Same handler as cmd 1002, different case address.)
         */
        ret = gf_state_execute_operation(req_buf);
        break;

    case GF_CMD_CANCEL_TEST:    /* 1022 -> 0x1911a */
        /*
         * Cancel a test operation.
         * Calls: gf_state_cancel_test_operation(req_buf)
         */
        ret = gf_state_cancel_test_operation(req_buf);
        break;

    case GF_CMD_NAV_SET_MODE:   /* 1023 -> 0x19178 */
    case GF_CMD_NAV_SET_MODE2:  /* 1071 -> 0x1921a */
        /*
         * Set navigation mode.
         * Calls: gf_nav_set_mode(req_buf)
         * Both command IDs route to the same handler function.
         */
        ret = gf_nav_set_mode(req_buf);
        break;

    case GF_CMD_MEMCPY_OP:      /* 1078 -> 0x192c4 */
        /*
         * Memory copy operation (test/diagnostic).
         * Calls: cpl_memcpy (twice), then FUN_0x152b0
         */
        {
            /* Two cpl_memcpy calls followed by an internal function.
             * Exact semantics not fully recovered. */
            ret = GF_OK;
        }
        break;

    /* Commands 1085, 1090, 1091, 1101, 1102, 1104, 1105 have case
     * handlers beyond the decoded instruction range (5804 undecoded
     * tail bytes). Their behavior cannot be determined from the
     * available disassembly. */
    case GF_CMD_1085:
    case GF_CMD_1090:
    case GF_CMD_1091:
    case GF_CMD_1101:
    case GF_CMD_1102:
    case GF_CMD_1104:
    case GF_CMD_1105:
        ret = GF_ERR_UNKNOWN_CMD;
        break;

    default:
        /*
         * Default handler at 0x1896a.
         * All reserved/unimplemented command IDs (1001, 1003, 1004,
         * 1019, 1024-1070, 1072-1077, 1079-1084, 1086-1089, 1092-1100,
         * 1103) route here. Also reached when cmd_id - 1000 > 105.
         */
        ret = GF_ERR_UNKNOWN_CMD;
        break;
    }

    return ret;
}

/* ---------------------------------------------------------------------------
 * Command name lookup (gf_strcmd @ 0x6319c)
 * ---------------------------------------------------------------------------
 *
 * The binary contains a gf_strcmd function that maps command IDs to
 * string names for logging. It uses a table of {cmd_id, name_ptr} pairs
 * (8 bytes per entry). The table is searched linearly when the direct
 * index (cmd_id - 1000) doesn't match.
 *
 * The table structure from decompilation:
 *   - Direct index: table[cmd_id - 1000] if table[cmd_id-1000].cmd_id == cmd_id
 *   - Linear search: up to ~40 entries scanned 8 at a time
 *
 * This reconstruction provides a simplified lookup based on the
 * command table above.
 */
const char *gf_cmd_name(u32 cmd_id)
{
    for (u32 i = 0; i < GF_CMD_TABLE_COUNT; i++) {
        if (gf_cmd_table[i].cmd_id == cmd_id)
            return gf_cmd_table[i].name;
    }
    return "UNKNOWN";
}

/* ---------------------------------------------------------------------------
 * Dispatch table entry lookup (for documentation/tooling)
 * ---------------------------------------------------------------------------
 */
const gf_cmd_entry_t *gf_cmd_lookup(u32 cmd_id)
{
    for (u32 i = 0; i < GF_CMD_TABLE_COUNT; i++) {
        if (gf_cmd_table[i].cmd_id == cmd_id)
            return &gf_cmd_table[i];
    }
    return NULL;
}
