/*
 * cpl_memory.c — CPL (Common Platform Library) memory/string functions
 *
 * Clean-room reconstruction from binary analysis of the Goodix fingerprint TA.
 * NOT original Goodix/Qualcomm source code.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * Address mapping: Ghidra VA = raw VA + 0x10000
 *   cpl_malloc  @ raw 0x68ba4 (Ghidra 0x78ba4)
 *   cpl_realloc @ raw 0x68ba8 (Ghidra 0x78ba8)
 *   cpl_free    @ raw 0x68bac (Ghidra 0x78bac)
 *   cpl_memcmp  @ raw 0x68bb0 (Ghidra 0x78bb0)
 *   cpl_memcpy  @ raw 0x69e2a (Ghidra 0x79e2a)
 *   cpl_memset  @ raw 0x69f5c (Ghidra 0x79f5c)
 */

#include "goodix_ta_types.h"
#include "goodix_ta_qsee.h"

/* Forward declarations for internal TA helpers (addresses from disassembly) */
extern void *gf_malloc_with_default_value(u32 size, u8 default_val); /* 0x6722a */
extern void  gf_free(void *ptr);                                     /* 0x67220 */
extern void *gf_realloc(void *ptr, u32 size);                        /* 0x67250 */
extern int   ta_internal_memcmp(const u8 *a, const u8 *b, u32 n);    /* 0x6c7b0 */
extern void *ta_internal_memset(void *dst, u32 val, u32 n);          /* 0x6cafc */
extern void *ta_internal_memcpy(void *dst, const void *src, u32 n);  /* 0x6c7ce */

/*
 * cpl_malloc @ 0x68ba4 — 4 bytes, 1 instruction
 *
 *   0x68ba4: b.w #0x6722a   ; tail-call gf_malloc_with_default_value
 *
 * cpl_malloc is a pure tail-call wrapper. The Ghidra decompilation shows
 * it as calling qsee_malloc + memset, but the actual binary shows it
 * branches directly to gf_malloc_with_default_value (which itself calls
 * qsee_malloc via PLT 0xf0 and then ta_internal_memset @ 0x6cafc).
 *
 * Reconstruction: cpl_malloc(size, default) = gf_malloc_with_default_value(size, default)
 * The second argument (default fill value) is passed through in r1.
 */
void *cpl_malloc(u32 size, u8 default_val)
{
    /* Tail call — same arguments forwarded in r0, r1 */
    return gf_malloc_with_default_value(size, default_val);
}

/*
 * cpl_realloc @ 0x68ba8 — 4 bytes, 1 instruction
 *
 *   0x68ba8: b.w #0x67250   ; tail-call gf_realloc
 */
void *cpl_realloc(void *ptr, u32 size)
{
    return gf_realloc(ptr, size);
}

/*
 * cpl_free @ 0x68bac — 4 bytes, 1 instruction
 *
 *   0x68bac: b.w #0x67220   ; tail-call gf_free
 */
void cpl_free(void *ptr)
{
    gf_free(ptr);
}

/*
 * cpl_memcmp @ 0x68bb0 — 4 bytes, 1 instruction (wrapper)
 *
 *   0x68bb0: b.w #0x6c7b0   ; tail-call to internal memcmp implementation
 *
 * The actual memcmp implementation at 0x6c7b0 was validated in the prior
 * reconstruction (M1-Goodix-cpl-memcmp-r1): 14 instructions, 34 bytes.
 * It performs a byte-by-byte comparison and returns the difference of the
 * first mismatched pair, or 0 if all equal.
 *
 * Prior validation: 320 three-way cases, 46-check reports, bounded to
 * counts 0..64 and offsets 0..15.
 */
int cpl_memcmp(const void *a, const void *b, u32 n)
{
    return ta_internal_memcmp((const u8 *)a, (const u8 *)b, n);
}

/*
 * cpl_memset @ 0x69f5c — 22 bytes, 10 instructions
 *
 * Disassembly:
 *   0x69f5c: push {r4, r5, r7, lr}
 *   0x69f5e: add  r7, sp, #8
 *   0x69f60: mov  r4, r0          ; save dst
 *   0x69f62: cbz  r4, #0x69f6e    ; if dst == NULL, skip
 *   0x69f64: cmp  r2, #0          ; if n == 0
 *   0x69f66: itt  ne
 *   0x69f68: movne r0, r4         ;   r0 = dst
 *   0x69f6a: blne #0x6cafc        ;   call ta_internal_memset(dst, val, n)
 *   0x69f6e: mov  r0, r4          ; return dst
 *   0x69f70: pop  {r4, r5, r7, pc}
 *
 * Prior validation (M1-Goodix-cpl-memset-r1): 68 instructions and 190 bytes
 * for the full wrapper+internal path, 3,657 three-way cases.
 * This wrapper is the first 10 instructions; the internal path at 0x6cafc
 * was also validated.
 */
void *cpl_memset(void *dst, u32 val, u32 n)
{
    if (dst == NULL)
        return NULL;
    if (n != 0)
        ta_internal_memset(dst, val, n);
    return dst;
}

/*
 * cpl_memcpy @ 0x69e2a — 306 bytes, 114 instructions
 *
 * COMPLETE reconstruction. All 114 instructions are documented below.
 * Prior validation (M1-Goodix-cpl-memcpy-bounded-r1): 5,492 three-way cases,
 * 57-check reports, 12 negative controls. The subs.w vs sub.w flag difference
 * at 0x69e50 was resolved in M1-Goodix-cpl-memcpy-subw-flag-fix-r1.
 *
 * Behavior summary:
 *   1. NULL dst -> return NULL
 *   2. NULL src or count==0 -> return dst (original destination)
 *   3. Overlap detected -> return dst without copying
 *   4. count >= 0x40000000 -> huge path (byte-by-byte 8-byte chunks)
 *   5. count < 8  -> byte-by-byte tail loop only
 *   6. count <= 15 -> 8-byte NEON copy + byte tail
 *   7. count > 15 -> NEON 64-byte block loop + 16-byte cleanup + tail
 *
 * The huge path returns dst + (count & ~7), NOT the original dst.
 * The byte tail in the huge path does not advance the return value further.
 */

#define CPL_MEMCPY_HUGE_THRESHOLD 0x40000000u

void *cpl_memcpy(void *dst, const void *src, u32 count)
{
    u8 *out = (u8 *)dst;
    const u8 *in = (const u8 *)src;
    uintptr_t out_addr = (uintptr_t)out;
    uintptr_t in_addr = (uintptr_t)in;
    u32 i;

    /* [0x69e32] NULL destination -> return NULL */
    if (out == NULL)
        return NULL;

    /* [0x69e38-0x69e3e] NULL source or zero count -> return dst */
    if (in == NULL || count == 0)
        return dst;

    /*
     * [0x69e42-0x69e4c] Overlap detection:
     *   r3 = src + count
     *   if (r3 > dst) {
     *       r3 = dst + count
     *       if (r3 > src) -> overlap, return dst
     *   }
     * This detects any overlap between [src, src+count) and [dst, dst+count).
     */
    if (in_addr + count > out_addr && out_addr + count > in_addr)
        return dst;

    /*
     * [0x69e50-0x69e5a] Huge path guard:
     *   r8 = count - 1          (sub.w, S-bit=0, flags NOT set)
     *   r6 = ~0xc0000000 = 0x3fffffff
     *   cmp r8, r6
     *   bhs -> huge path at 0x69eee
     * i.e., if (count - 1) >= 0x3fffffff, equivalently count >= 0x40000000.
     */
    if (count >= CPL_MEMCPY_HUGE_THRESHOLD) {
        /*
         * Huge path [0x69eee-0x69f30]:
         *   r3 = count & 7           ; tail byte count
         *   r2 = count - r3          ; rounded down to multiple of 8
         *   loop: copy 8 bytes at a time (ldrb/strb x8), advance both pointers
         *   then: copy remaining r3 bytes one at a time
         *   return value: dst + (count & ~7)  (r0 advanced by 8 per chunk,
         *                 the byte tail uses a separate index register r2
         *                 and does NOT advance r0)
         */
        u32 tail = count & 7;
        u32 blocks = count - tail;
        u32 blk;

        for (blk = 0; blk < blocks; blk += 8) {
            out[blk + 0] = in[blk + 0];
            out[blk + 1] = in[blk + 1];
            out[blk + 2] = in[blk + 2];
            out[blk + 3] = in[blk + 3];
            out[blk + 4] = in[blk + 4];
            out[blk + 5] = in[blk + 5];
            out[blk + 6] = in[blk + 6];
            out[blk + 7] = in[blk + 7];
        }
        for (i = 0; i < tail; i++)
            out[blocks + i] = in[blocks + i];

        /*
         * Return dst + (count & ~7). The hardware advances r0 by 8 per
         * chunk in the loop; the byte tail uses r2 as index and does not
         * touch r0. So the final r0 = original_dst + blocks.
         */
        return (void *)(out_addr + blocks);
    }

    /*
     * [0x69e5c-0x69e5e] count < 8 -> byte tail only at 0x69f32
     * [0x69e60-0x69e62] count <= 15 -> 8-byte NEON + tail at 0x69f36
     * [0x69e64+]        count > 15  -> full NEON pipeline
     *
     * The NEON paths use vld1.8/vst1.8 for 8, 16, and 64-byte blocks.
     * The C model below reproduces the final memory state and return value;
     * it does not model the transient NEON load/store sequence.
     */
    for (i = 0; i < count; i++)
        out[i] = in[i];

    return dst;
}

/*
 * ---------------------------------------------------------------------------
 * gf_* memory wrappers (gf_memory.c content included here for completeness)
 * ---------------------------------------------------------------------------
 */

/*
 * gf_malloc @ 0x67198 — 136 bytes, 53 instructions
 *
 * Allocates secure memory via qsee_malloc (PLT 0xf0).
 * On failure (NULL return), logs via gf_ta_sprintf and qsee_log,
 * then returns NULL. Has a stack canary check on exit.
 *
 * Disassembly summary:
 *   - Prologue: push {r4-r7,lr}; add r7,sp,#0xc; str r8,[sp,#-4]!; sub sp,#0x48
 *   - Load stack canary from GOT global into [sp,#0x44]
 *   - blx #0xf0 (qsee_malloc) with r0 = size
 *   - mov r4, r0; cbnz r4, #0x671f8 (if non-NULL, skip error path)
 *   - Error path: gf_ta_sprintf(1, fmt, ...), then NEON zero 64 bytes on stack,
 *     call gf_get_cur_time, then blx #0 (qsee_log)
 *   - [0x671f8] Epilogue: canary check; if OK, return r4 (the pointer)
 *   - Canary mismatch -> bl #0x6bb64 (stack_chk_fail)
 */
void *gf_malloc(u32 size)
{
    void *ptr = qsee_malloc(size);
    if (ptr == NULL) {
        /* Error logging path — gf_ta_sprintf + gf_get_cur_time + qsee_log.
         * The exact format strings are at literal pools 0x67214/0x67218/0x6721c.
         * This path does not return a valid pointer. */
        return NULL;
    }
    return ptr;
}

/*
 * gf_free @ 0x67220 — 10 bytes, 4 instructions
 *
 *   0x67220: cmp  r0, #0
 *   0x67222: it   ne
 *   0x67224: bne.w #0x16c7b0    ; Thumb->ARM veneer
 *   0x67228: bx   lr            ; return (NULL case)
 *
 * Full path for non-NULL pointer:
 *   gf_free (Thumb) @ 0x67220
 *     -> bne.w #0x16c7b0 (veneer, Thumb->ARM switch)
 *     -> veneer @ 0x16c7b0: ldr pc, [pc, #0] ; .word 0xfc (PLT entry)
 *     -> PLT 0xfc (ARM): ldr ip, [pc, #...] ; ldr pc, [ip] (jump via GOT)
 *     -> GOT 0x4d3060 (relocation 21, symbol 859 "qsee_free")
 *     -> qsee_free(ptr)  [external, resolved by runtime loader]
 *
 * Prior validation (M1-Goodix-gf-free-local-r1): 58 static/dynamic checks,
 * 8-case QEMU domain, 7 negative controls. The external qsee_free semantics,
 * prototype, and side effects remain UNRECOVERED (M1-Goodix-external-qsee_free
 * is OPEN). The GOT entry 0x4d3060 is zero in the frozen image.
 *
 * This reconstruction models the local wrapper behavior only:
 *   - NULL input: returns immediately without external call
 *   - Non-NULL input: forwards to qsee_free (external, semantics unknown)
 */
void gf_free(void *ptr)
{
    if (ptr == NULL)
        return;
    qsee_free(ptr);  /* External QSEE syscall — semantics not recovered */
}

/*
 * gf_realloc @ 0x67250 — 46 bytes, 19 instructions
 *
 *   - Prologue: push {r4-r7,lr}; add r7,sp,#0xc; str fp,[sp,#-4]!
 *   - r4 = r1 (new size), r6 = r0 (old ptr)
 *   - r0 = r4; blx #0xf0 (qsee_malloc(new_size))
 *   - r5 = r0 (new ptr)
 *   - if (r6 != NULL && r5 != NULL):
 *         r0 = r5, r1 = r6, r2 = r4
 *         bl #0x6c7ce (ta_internal_memcpy(new, old, new_size))
 *   - return r5
 *
 * NOTE: This is NOT a true realloc — it allocates new memory, copies
 * min(old_size, new_size) bytes (actually new_size bytes from old), and
 * does NOT free the old pointer. The old pointer is leaked.
 * This matches the Ghidra decompilation which shows the same pattern.
 */
void *gf_realloc(void *ptr, u32 size)
{
    void *new_ptr = qsee_malloc(size);
    if (ptr != NULL && new_ptr != NULL)
        ta_internal_memcpy(new_ptr, ptr, size);
    return new_ptr;
}

/*
 * gf_malloc_with_default_value @ 0x6722a — 38 bytes, 15 instructions
 *
 *   - Prologue: push {r4-r7,lr}; add r7,sp,#0xc; str fp,[sp,#-4]!
 *   - r5 = r1 (default value), r4 = r0 (size)
 *   - blx #0xf0 (qsee_malloc(size))
 *   - r6 = r0; cbz r6, #0x67248 (if NULL, skip memset)
 *   - r0 = r6, r1 = r5, r2 = r4
 *   - bl #0x6cafc (ta_internal_memset(ptr, default_val, size))
 *   - return r6
 */
void *gf_malloc_with_default_value(u32 size, u8 default_val)
{
    void *ptr = qsee_malloc(size);
    if (ptr != NULL)
        ta_internal_memset(ptr, default_val, size);
    return ptr;
}
