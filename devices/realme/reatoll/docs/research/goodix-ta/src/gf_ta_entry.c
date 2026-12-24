/*
 * gf_ta_entry.c — TA entry points and command dispatch
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * These are the main entry points called by the QSEE runtime when the
 * non-secure world (HAL/daemon) sends commands to the TA. The entry
 * points follow the GP (GlobalPlatform) TEE API convention:
 *   - TA_CreateEntryPoint: called when the TA is loaded
 *   - TA_DestroyEntryPoint: called when the TA is unloaded
 *   - TA_InvokeCommandEntryPoint: called for each command
 *
 * Address mapping: Ghidra VA = raw VA + 0x10000
 *   gf_ta_create_entry_point      @ raw 0x17acc (Ghidra 0x27acc) — 304 bytes
 *   gf_ta_destroy_entry_point     @ raw 0x17ed4 (Ghidra 0x27ed4) — 248 bytes
 *   gf_ta_invoke_cmd_entry_point  @ raw 0x185b0 (Ghidra 0x285b0) — 9700 bytes
 *   gf_ta_invoke_dump_cmd_entry_point  @ raw 0x1b1e0
 *   gf_ta_invoke_test_cmd_entry_point  @ raw 0x1c96c
 *   gf_ta_invoke_user_cmd_entry_point  @ raw 0x204b4
 */

#include "goodix_ta_types.h"
#include "goodix_ta_qsee.h"

/* Internal TA helpers */
extern void gf_ta_sprintf(u32 level, const char *fmt, ...); /* 0x1c868 */
extern u64  gf_get_cur_time(void *ts);                       /* 0x67ff0 */
extern int  gf_config_init(void);                            /* 0x63c4c */
extern int  gf_sensor_init(void);                            /* 0x5d2c */
extern int  gf_ta_context_init(void);                        /* 0x1ac98 */
extern const char *gf_strerror(int err);                     /* 0x6a388 */

/*
 * gf_ta_create_entry_point @ 0x17acc — 304 bytes, 97 instructions
 *
 * Called by the QSEE runtime when the TA is first loaded.
 * Initializes the TA's global state, sensor configuration, and
 * secure context.
 *
 * Disassembly summary:
 *   - Prologue with NEON saves, stack canary
 *   - gf_ta_sprintf(4, ...) — debug logging
 *   - gf_get_cur_time + qsee_log — timestamped log entry
 *   - bl #0x63c4c (gf_config_init) — load configuration
 *   - bl #0x5d2c (gf_sensor_init) — initialize sensor
 *   - If sensor_init fails: gf_ta_context_init, check result
 *   - On error: gf_strerror + gf_ta_sprintf(1, ...) error logging
 *   - Stack canary check on exit
 *
 * Returns: 0 on success, error code on failure.
 */
int gf_ta_create_entry_point(void)
{
    int ret;

    /* Initialize configuration subsystem */
    gf_config_init();

    /* Initialize fingerprint sensor */
    ret = gf_sensor_init();
    if (ret != 0) {
        /* Try context init as fallback */
        ret = gf_ta_context_init();
        if (ret != 0) {
            /* Log error via gf_strerror + gf_ta_sprintf */
            const char *err_str = gf_strerror(ret);
            (void)err_str;
            return ret;
        }
    }
    return GF_OK;
}

/*
 * gf_ta_destroy_entry_point @ 0x17ed4 — 248 bytes
 *
 * Called by the QSEE runtime when the TA is being unloaded.
 * Cleans up global state, closes sensor, frees resources.
 *
 * STATUS: Partially reconstructed from symbol size and naming.
 * Full disassembly available at:
 *   reference/disasm/gf_ta_destroy_entry_point_0x17ed4_thumb.txt
 */
int gf_ta_destroy_entry_point(void)
{
    /* Cleanup path — exact calls not fully recovered.
     * Expected: gf_ta_context_deinit, gf_secspi_close, sensor power-down. */
    return GF_OK;
}

/*
 * gf_ta_invoke_cmd_entry_point @ 0x185b0 — 9700 bytes
 *
 * Main command dispatcher. Called by QSEE runtime for each command
 * sent from the non-secure world. This is the largest single function
 * in the TA (9700 bytes) and routes commands to the appropriate
 * handlers based on the command ID.
 *
 * The Ghidra decompilation shows only an error stub (gf_ta_sprintf
 * with "subroutine does not return"), indicating the function uses
 * a jump table or computed goto that Ghidra could not resolve.
 *
 * From the FINGERPRINT_IMPLEMENTATION.md and gf_ta_proto.h, the
 * known command IDs include:
 *   GF_CMD_DETECT_SENSOR       1000
 *   GF_CMD_INIT                1001
 *   GF_CMD_INIT_FINISHED       1005
 *   GF_CMD_PRE_ENROLL          1006
 *   GF_CMD_ENROLL              1007
 *   GF_CMD_POST_ENROLL         1008
 *   GF_CMD_CANCEL              1009
 *   GF_CMD_AUTHENTICATE        1010
 *   GF_CMD_SAVE                1012
 *   GF_CMD_REMOVE              1013
 *   GF_CMD_SET_ACTIVE_GROUP    1014
 *   GF_CMD_ENUMERATE           1015
 *   GF_CMD_IRQ                 1016
 *   GF_CMD_AUTHENTICATE_FINISH 1086
 *   TEST_INTERRUPT_PIN         1052
 *   TEST_UNTRUSTED_ENROLL      1060
 *
 * STATUS: NOT YET RECONSTRUCTED — the dispatch logic requires
 * detailed analysis of the 196KB disassembly at:
 *   reference/disasm/gf_ta_invoke_cmd_entry_point_0x185b0_thumb.txt
 *
 * The prior reconstruction (M1-Goodix-dispatch2-r2) validated the
 * TBB dispatchers at 0x88bb8 and 0x88bf0 with 514 checks and 703 cases.
 */

/*
 * Command IDs observed from the HAL protocol analysis.
 * Source: repos/realme-6-pro-nura/FINGERPRINT_IMPLEMENTATION.md
 * and gf_ta_proto.h
 */
#define GF_CMD_DETECT_SENSOR        1000
#define GF_CMD_INIT                 1001
#define GF_CMD_INIT_FINISHED        1005
#define GF_CMD_PRE_ENROLL           1006
#define GF_CMD_ENROLL               1007
#define GF_CMD_POST_ENROLL          1008
#define GF_CMD_CANCEL               1009
#define GF_CMD_AUTHENTICATE         1010
#define GF_CMD_SAVE                 1012
#define GF_CMD_REMOVE               1013
#define GF_CMD_SET_ACTIVE_GROUP     1014
#define GF_CMD_ENUMERATE            1015
#define GF_CMD_IRQ                  1016
#define GF_CMD_AUTHENTICATE_FINISH  1086
#define GF_TEST_INTERRUPT_PIN       1052
#define GF_TEST_UNTRUSTED_ENROLL    1060

/*
 * Command dispatcher — reconstructive model.
 *
 * The actual dispatcher uses a TBB (Thumb Table Branch) instruction
 * for the command ID switch. The prior reconstruction validated
 * dispatchers at 0x88bb8 and 0x88bf0. This C model shows the
 * expected routing structure.
 */
int gf_ta_invoke_cmd_entry_point(u32 cmd_id, void *req, void *resp)
{
    switch (cmd_id) {
    case GF_CMD_DETECT_SENSOR:
        /* -> gf_hw_detect_sensor @ 0x40450 */
        break;
    case GF_CMD_INIT:
        /* -> gf_milan_chip_init @ 0x40ec8 */
        break;
    case GF_CMD_PRE_ENROLL:
        /* -> gf_ta_pre_enroll @ 0x24518 */
        break;
    case GF_CMD_ENROLL:
        /* -> gf_ta_enroll @ 0x24894 */
        break;
    case GF_CMD_POST_ENROLL:
        /* -> gf_ta_post_enroll @ 0x25d30 */
        break;
    case GF_CMD_AUTHENTICATE:
        /* -> gf_fingerlist_authenticate path */
        break;
    case GF_CMD_SAVE:
        /* -> gf_fingerlist_add + gf_tee_write_object_data */
        break;
    case GF_CMD_REMOVE:
        /* -> gf_ta_remove @ 0x273d8 */
        break;
    case GF_CMD_ENUMERATE:
        /* -> gf_ta_enumerate @ 0x27944 */
        break;
    case GF_CMD_CANCEL:
        /* -> gf_ta_cancel @ 0x2614c */
        break;
    case GF_CMD_IRQ:
        /* -> gf_irq @ 0x6ce1c */
        break;
    default:
        return GF_ERROR_INVALID;
    }
    return GF_OK;
}
