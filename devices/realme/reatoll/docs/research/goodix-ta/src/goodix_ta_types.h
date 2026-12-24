/*
 * goodix_ta_types.h — Common type definitions for Goodix fingerprint TA
 *
 * Clean-room reconstruction from binary analysis of goodixfp.mdt/b00-b07
 * (Realme 6 Pro, SM7125, codename "reatoll").
 *
 * NOT original Goodix/Qualcomm source code. This is a reviewable
 * reconstruction derived from disassembly and decompilation of the
 * PAS-signed TA binary. The TA cannot be rebuilt and loaded due to
 * PAS (Product Activation Signature) signing.
 *
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 */

#ifndef GOODIX_TA_TYPES_H
#define GOODIX_TA_TYPES_H

#include <stdint.h>
#include <stddef.h>

/* Fixed-width aliases matching the TA's ARM EABI conventions */
typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int8_t   i8;
typedef int16_t  i16;
typedef int32_t  i32;
typedef int64_t  i64;

/* QSEE error codes observed in the TA */
#define GF_OK              0
#define GF_ERROR_GENERIC   0x3eb   /* 1003 — generic failure (seen in gf_spi_write/read) */
#define GF_ERROR_INVALID   0x3f2   /* 1010 — invalid parameter (seen in gf_aes_encrypt/decrypt) */

/*
 * Stack canary layout observed across many TA functions.
 * Functions prologue with:
 *   push {r4-r7, lr}; add r7, sp, #0xc; str fp, [sp, #-4]!; sub sp, #N
 * and load a canary value from a GOT-referenced global into [sp, #N-4].
 * The epilogue compares and branches to 0x6bb64 (stack_chk_fail path)
 * on mismatch.
 */
#define GF_STACK_CANARY_OFFSET 0x44  /* typical offset in 0x48-byte frames */

/*
 * QSEE PLT stub addresses (ARM mode, at start of executable segment).
 * These are the `blx #0xNN` targets used for QSEE syscall imports.
 * The PLT entry jumps through the GOT, which the runtime loader fills.
 */
#define QSEE_PLT_PRINTF        0x00
#define QSEE_PLT_LOG           0x0c
#define QSEE_PLT_REG_SHARED    0x18
#define QSEE_PLT_PREP_SECREAD  0x24
#define QSEE_PLT_SPI_OPEN      0x54
#define QSEE_PLT_SPI_CLOSE     0x60
#define QSEE_PLT_TLMM_GET_GPIO 0x6c
#define QSEE_PLT_TLMM_CFG_GPIO 0x78
#define QSEE_PLT_TLMM_SEL_MODE 0x84
#define QSEE_PLT_TLMM_GPIO_OUT 0x90
#define QSEE_PLT_TLMM_REL_GPIO 0x9c
#define QSEE_PLT_SPI_WRITE     0xa8
#define QSEE_PLT_SPI_FULL_DUP  0xb4
#define QSEE_PLT_GET_UPTIME    0xc0
#define QSEE_PLT_GET_RANDOM    0xcc
#define QSEE_PLT_DECAP_MSG     0xd8
#define QSEE_PLT_HMAC          0xe4
#define QSEE_PLT_MALLOC        0xf0
#define QSEE_PLT_FREE          0xfc

#endif /* GOODIX_TA_TYPES_H */
