/* SPDX-License-Identifier: Apache-2.0 */
/*
 * How ARM64EC code calls a function that takes any number of arguments when
 * that function is x86-64 code.
 *
 * clang makes such a thunk for every object that needs one, but passes on the
 * registers x4 (where the arguments on the stack are) and x5 (how many bytes)
 * as if they were the fifth and sixth argument. It is met whenever a function
 * like NdrClientCall2 or wsprintfW is imported "delayed": the linker's code
 * for the first call is x86-64 code. The first question to a service then
 * wrote its answer to the wrong place.
 *
 * "largest": the linker takes this one instead of clang's.
 */
    .section .wowthk$aa,"xr",largest,"$iexit_thunk$cdecl$i8$varargs"
    .globl "$iexit_thunk$cdecl$i8$varargs"
    .p2align 2
"$iexit_thunk$cdecl$i8$varargs":
    .seh_proc "$iexit_thunk$cdecl$i8$varargs"
    stp x29, x30, [sp, #-16]!
    .seh_save_fplr_x 16
    mov x29, sp
    .seh_set_fp
    .seh_endprologue
    /* Highest address first, so that a new page of the stack is reached in order. */
    add x8, x5, #7
    and x8, x8, #~7
    add x15, x8, #8
    and x15, x15, #~15
    sub sp, sp, x15
    mov x6, sp
1:  cbz x8, 2f
    sub x8, x8, #8
    ldr x7, [x4, x8]
    str x7, [x6, x8]
    b 1b
2:  /* A callee may look for floating-point values in either kind of register. */
    fmov d0, x0
    fmov d1, x1
    fmov d2, x2
    fmov d3, x3
    sub sp, sp, #32
    adrp x16, __os_arm64x_dispatch_call_no_redirect
    ldr x16, [x16, :lo12:__os_arm64x_dispatch_call_no_redirect]
    blr x16
    mov x0, x8
    .seh_startepilogue
    mov sp, x29
    .seh_set_fp
    ldp x29, x30, [sp], #16
    .seh_save_fplr_x 16
    .seh_endepilogue
    ret
    .seh_endfunclet
    .seh_endproc
    /* Longer than clang's, whatever that grows to. */
    .space 64
