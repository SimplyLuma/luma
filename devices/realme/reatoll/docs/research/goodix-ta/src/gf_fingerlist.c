/*
 * gf_fingerlist.c — Fingerprint template list management
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * The fingerlist is the in-memory database of enrolled fingerprint
 * templates. It supports add, remove, enumerate, and authenticate
 * (match) operations. The list is persisted to the TEE secure
 * filesystem via the gf_tee_* functions.
 *
 * Address mapping: Ghidra VA = raw VA + 0x10000
 *   gf_fingerlist_init       @ raw 0x2528  (Ghidra 0x12528)
 *   gf_fingerlist_destroy    @ raw 0x2c62c (Ghidra 0x1262c)
 *   gf_fingerlist_add_finger_node @ raw 0x2c5c (Ghidra 0x12c5c) — 764 bytes
 *   gf_fingerlist_add        @ raw 0x31f0  (Ghidra 0x131f0) — 1764 bytes
 *   gf_fingerlist_remove     @ raw 0x3b04  (Ghidra 0x13b04) — 800 bytes
 *   gf_fingerlist_enumerate  @ raw 0x38d4  (Ghidra 0x138d4)
 *   gf_fingerlist_authenticate @ raw 0x47d8 (Ghidra 0x147d8) — 396 bytes
 *   gf_fingerlist_find_finger_by_id @ raw 0x2944 (Ghidra 0x12944)
 */

#include "goodix_ta_types.h"
#include "goodix_ta_qsee.h"

/* Internal TA helpers */
extern void  gf_ta_sprintf(u32 level, const char *fmt, ...); /* 0x1c868 */
extern u64   gf_get_cur_time(void *ts);                       /* 0x67ff0 */
extern void *gf_malloc(u32 size);                             /* 0x67198 */
extern void  gf_free(void *ptr);                              /* 0x67220 */

/*
 * Finger list node — a single enrolled fingerprint template entry.
 * Layout inferred from disassembly of gf_fingerlist_* functions.
 * The node is a linked-list element with template metadata.
 *
 * Offset 0x00: next pointer (linked list)
 * Offset 0x20: next pointer (secondary link, seen at 0x485a: ldr r6, [r8, #0x20])
 * Other fields: finger ID, group ID, template data pointer, status flags
 *
 * The exact layout is NOT fully recovered. This is a reconstructive
 * approximation based on observed offset accesses.
 */
typedef struct gf_finger_node {
    struct gf_finger_node *next;       /* +0x00: list linkage */
    u32  finger_id;                     /* +0x04: unique finger identifier */
    u32  group_id;                      /* +0x08: active group ID */
    u32  status;                        /* +0x0c: enrollment status flags */
    u32  weight;                        /* +0x10: match weight/score */
    void *template_data;                /* +0x14: pointer to template blob */
    u32  template_size;                 /* +0x18: template blob size */
    struct gf_finger_node *next_alt;    /* +0x20: secondary linkage (seen in auth) */
    /* ... additional fields not fully recovered ... */
} gf_finger_node_t;

/*
 * Finger list head — global list manager.
 */
typedef struct {
    gf_finger_node_t *head;    /* First node in list */
    u32 count;                 /* Number of enrolled fingers */
    u32 max_count;             /* Maximum allowed fingers */
    u32 active_group_id;       /* Currently active group */
} gf_fingerlist_t;

extern gf_fingerlist_t gf_fingerlist;  /* Global instance */

/*
 * gf_fingerlist_add_finger_node @ 0x2c5c — 764 bytes
 *
 * Allocates and initializes a new finger node, adding it to the list.
 *
 * STATUS: Partially reconstructed from disassembly shape.
 * The function allocates a node via gf_malloc, initializes fields,
 * and links it into the list.
 */
gf_finger_node_t *gf_fingerlist_add_finger_node(u32 finger_id, u32 group_id)
{
    gf_finger_node_t *node = (gf_finger_node_t *)gf_malloc(sizeof(gf_finger_node_t));
    if (node == NULL)
        return NULL;

    /* Initialize fields — exact offsets from disassembly analysis pending */
    node->next = NULL;
    node->finger_id = finger_id;
    node->group_id = group_id;
    node->status = 0;
    node->template_data = NULL;
    node->template_size = 0;
    node->next_alt = NULL;

    return node;
}

/*
 * gf_fingerlist_add @ 0x31f0 — 1764 bytes
 *
 * Adds a new fingerprint template to the list. This is the main
 * enrollment storage path — it takes encoded template data and
 * creates a new list entry, then persists to secure storage.
 *
 * STATUS: Partially reconstructed. The function is large (1764 bytes)
 * and involves template encoding, CRC calculation, and TEE storage.
 * Full reconstruction requires detailed analysis of the disassembly
 * at reference/disasm/gf_fingerlist_add_0x31f0_thumb.txt (64KB).
 *
 * Expected interface (inferred):
 *   int gf_fingerlist_add(u32 group_id, const void *template_data, u32 template_size,
 *                          u32 *finger_id_out)
 */
int gf_fingerlist_add(u32 group_id, const void *template_data,
                       u32 template_size, u32 *finger_id_out)
{
    gf_finger_node_t *node;
    u32 new_id;

    /* Generate a new finger ID — actual algorithm at
     * gf_fingerlist_generate_finger_id @ 0x2f58 */
    new_id = 1;  /* Placeholder — actual ID generation not reconstructed */

    node = gf_fingerlist_add_finger_node(new_id, group_id);
    if (node == NULL)
        return GF_ERROR_GENERIC;

    /* Store template data — actual encoding via EncodeFingerTemplate */
    node->template_data = (void *)template_data;
    node->template_size = template_size;

    /* Link into list — actual linkage logic not fully recovered */
    node->next = gf_fingerlist.head;
    gf_fingerlist.head = node;
    gf_fingerlist.count++;

    if (finger_id_out != NULL)
        *finger_id_out = new_id;

    return GF_OK;
}

/*
 * gf_fingerlist_remove @ 0x3b04 — 800 bytes
 *
 * Removes a fingerprint template from the list and deletes it from
 * secure storage.
 *
 * STATUS: Partially reconstructed from disassembly shape.
 *
 * Expected interface:
 *   int gf_fingerlist_remove(u32 finger_id)
 */
int gf_fingerlist_remove(u32 finger_id)
{
    gf_finger_node_t **prev = &gf_fingerlist.head;
    gf_finger_node_t *node = gf_fingerlist.head;

    while (node != NULL) {
        if (node->finger_id == finger_id) {
            *prev = node->next;
            if (node->template_data != NULL)
                gf_free(node->template_data);
            gf_free(node);
            gf_fingerlist.count--;
            return GF_OK;
        }
        prev = &node->next;
        node = node->next;
    }
    return GF_ERROR_GENERIC;
}

/*
 * gf_fingerlist_authenticate @ 0x47d8 — 396 bytes, 125 instructions
 *
 * Searches the finger list for a matching template during authentication.
 * This is a critical security function — it determines whether a
 * presented fingerprint matches an enrolled template.
 *
 * Disassembly analysis (raw 0x47d8..0x4964):
 *   - Large prologue with NEON saves (vpush {d8, d9}), stack canary
 *   - Calls gf_ta_sprintf(4, ...) for logging
 *   - Calls gf_get_cur_time for timestamp
 *   - Iterates the finger list:
 *       r8 = current node, r6 = [r8, #0x10] (some count/flag)
 *       Loop at 0x4850: calls r5 (a callback/matcher function) with
 *         r0 = node, r1 = r4 (query template?)
 *       If callback returns non-zero: match found
 *         r6 = [r8, #0x20] (next_alt linkage), continue traversing
 *       If callback returns zero: continue to next node
 *   - On match: records the matching node in fp register
 *   - Epilogue: stack canary check
 *
 * The actual matching is delegated to a callback function (in r5),
 * which is likely fingerFeatureRecognition or a similar matcher.
 * This function is the list traversal wrapper, not the matcher itself.
 *
 * Expected interface (inferred):
 *   gf_finger_node_t *gf_fingerlist_authenticate(
 *       int (*matcher)(gf_finger_node_t *, void *),
 *       void *query_template)
 */
gf_finger_node_t *gf_fingerlist_authenticate(
    int (*matcher)(gf_finger_node_t *, void *),
    void *query_template)
{
    gf_finger_node_t *node = gf_fingerlist.head;
    gf_finger_node_t *match = NULL;

    while (node != NULL) {
        if (matcher(node, query_template) != 0) {
            match = node;
            /* Continue traversing via next_alt (+0x20) for multi-match */
            node = node->next_alt;
        } else {
            node = node->next;
        }
    }
    return match;
}

/*
 * ---------------------------------------------------------------------------
 * Fingerprint matching (fingerFeatureRecognition @ raw 0x10beb4)
 * ---------------------------------------------------------------------------
 * fingerFeatureRecognition @ raw 0x10beb4 — 716 bytes
 * fingerFeatureRecognitionNoStrategy @ raw 0x113e1c — 234 bytes
 * FpRecogPreProc @ raw 0x1242a8
 * FpRecogPostProc @ raw 0x1242cc
 *
 * These are the core fingerprint matching functions. They compare
 * extracted feature data against enrolled templates and produce a
 * match score. The actual matching algorithm is highly complex and
 * involves the obfuscated function names (e.g., _4y32KT7z5cCh,
 * b0vk3g6X8RjMs, etc.) which are the core biometric algorithm.
 *
 * STATUS: NOT YET RECONSTRUCTED — these require dedicated analysis.
 * The matching algorithm is the most security-critical and most
 * complex part of the TA.
 */

/*
 * ---------------------------------------------------------------------------
 * Authentication result (bio_set_auth_result / bio_get_auth_result)
 * ---------------------------------------------------------------------------
 * bio_set_auth_result @ raw 0x13bef0 — 368 bytes
 * bio_get_auth_result @ raw 0x13c060 — 468 bytes
 * bio_serialize_auth_result @ raw 0x13c360
 * bio_deserialize_auth_result @ raw 0x13c7b8
 * gf_bio_set_auth_result @ raw 0x6a7bc — 696 bytes
 *
 * These functions manage the authentication result token that is
 * passed back to the non-secure world after a successful match.
 * The token typically contains a HMAC-authenticated result that
 * the HAL uses to confirm the authentication to the framework.
 *
 * STATUS: NOT YET RECONSTRUCTED.
 */
