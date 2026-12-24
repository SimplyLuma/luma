/*
 * gf_spi.c — Secure SPI communication with the Goodix fingerprint sensor
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * The fingerprint sensor is attached via SPI and controlled exclusively
 * from the secure world. All SPI transactions go through QSEE syscalls
 * (qsee_spi_open/close/write/full_duplex) which mediate access to the
 * SPI controller hardware.
 *
 * Address mapping: Ghidra VA = raw VA + 0x10000
 *   gf_spi_init     @ raw 0x655f8 (Ghidra 0x755f8)
 *   gf_secspi_open  @ raw 0x65600 (Ghidra 0x75600)
 *   gf_secspi_close @ raw 0x656c4 (Ghidra 0x756c4)
 *   gf_hw_cs_high   @ raw 0x65754 (Ghidra 0x75754)
 *   gf_spi_write    @ raw 0x6593c (Ghidra 0x7593c)
 *   gf_spi_read     @ raw 0x65a58 (Ghidra 0x75a58)
 */

#include "goodix_ta_types.h"
#include "goodix_ta_qsee.h"

/* Internal TA helpers */
extern void gf_ta_sprintf(u32 level, const char *fmt, ...); /* 0x1c868 */
extern u64  gf_get_cur_time(void *ts);                       /* 0x67ff0 */
extern void gf_hw_cs_high(void);                             /* 0x65754 */
extern void *cpl_memset(void *dst, u32 val, u32 n);          /* 0x69f5c */

/*
 * SPI clock speeds observed in gf_spi_write/gf_spi_read.
 * Selected based on transfer length (r3 at call site):
 *   len <= 4:  960000 Hz  (0x000ea600)
 *   len <= 8:  4800000 Hz (0x00493e00)
 *   len > 8:   9600000 Hz (0x00927c00)
 */
#define GF_SPI_SPEED_SLOW    960000u    /* 0x000ea600 */
#define GF_SPI_SPEED_MEDIUM  4800000u   /* 0x00493e00 */
#define GF_SPI_SPEED_FAST    9600000u   /* 0x00927c00 */

/*
 * SPI transfer descriptor passed to qsee_spi_write.
 * Layout inferred from stack stores at gf_spi_write @ 0x6597e-0x65982:
 *   [sp+#4] = buffer pointer (r0 at entry)
 *   [sp+#8] = length (r2 at entry)
 */
typedef struct {
    const void *buf;
    u32 len;
} gf_spi_xfer_t;

/*
 * SPI full-duplex descriptor pair passed to qsee_spi_full_duplex.
 * Layout inferred from gf_spi_read @ 0x65ac6-0x65b06:
 *   [sp+#0x00] = tx_buf, [sp+#0x04] = tx_len
 *   [sp+#0x0c] = rx_buf, [sp+#0x10] = rx_len
 */
typedef struct {
    void *tx_buf;
    u32  tx_len;
    void *rx_buf;
    u32  rx_len;
} gf_spi_full_duplex_t;

/*
 * Global SPI state (addresses from GOT-relative literal pools).
 * These are pointers to driver-specific configuration structures
 * whose layout is not fully recovered.
 */
extern u32 gf_spi_handle;       /* SPI device handle, set by gf_secspi_open */
extern u32 gf_spi_clock_speed;  /* Current SPI clock, set before each xfer */
extern void *gf_spi_config;     /* SPI controller configuration blob */

/*
 * gf_spi_init @ 0x655f8 — 4 bytes, 2 instructions
 *
 *   0x655f8: movs r0, #0
 *   0x655fa: bx   lr
 *
 * Trivial stub — always returns 0 (success). No actual initialization.
 * The real SPI initialization happens in gf_secspi_open.
 */
int gf_spi_init(void)
{
    return 0;
}

/*
 * gf_secspi_open @ 0x65600 — 196 bytes, 82 instructions
 *
 * Opens the secure SPI channel to the fingerprint sensor.
 *
 * Disassembly summary:
 *   - Prologue with stack canary setup
 *   - Loads SPI config from GOT-referenced globals
 *   - Stores config values: [r1] = 1 (mode?), [r0+#0x14] = 0, [r0+#0x18] = 8 (bits/word)
 *   - blx #0x54 (qsee_spi_open) with r0 = spi_config
 *   - If return != 0: error logging via gf_ta_sprintf + qsee_log
 *   - Epilogue: stack canary check, return r4 (0 on success)
 *
 * The SPI config structure written before the call:
 *   offset 0x00: 64-bit value from literal pool (DAT_000756a0/DAT_000756a8)
 *   offset 0x08: 1 (u32)
 *   offset 0x14: 0 (u32)
 *   offset 0x18: 8 (u8) — bits per word
 */
int gf_secspi_open(void)
{
    int ret;

    /* Configure SPI parameters in the global config structure.
     * Exact layout recovered from vst1.32/str/strb instructions. */
    /* ... config setup omitted: writes to GOT-referenced globals ... */

    ret = qsee_spi_open((u32)(uintptr_t)gf_spi_config);
    if (ret != 0) {
        /* Error path: gf_ta_sprintf(1, fmt, ret) + timestamp + qsee_log.
         * Format string at literal 0x656bc (0xf8f34). */
        return ret;
    }
    return 0;
}

/*
 * gf_secspi_close @ 0x656c4 — 144 bytes, 57 instructions
 *
 * Closes the secure SPI channel and raises the chip-select GPIO.
 *
 * Disassembly summary:
 *   - Prologue with stack canary
 *   - blx #0x60 (qsee_spi_close) with r0 = spi_handle
 *   - If return != 0: error logging
 *   - If return == 0: call gf_hw_cs_high (raise CS GPIO)
 *   - Epilogue: stack canary check
 */
int gf_secspi_close(void)
{
    int ret = qsee_spi_close(gf_spi_handle);
    if (ret != 0) {
        /* Error logging path */
        return ret;
    }
    gf_hw_cs_high();
    return 0;
}

/*
 * gf_hw_cs_high @ 0x65754 — (size from symbol table)
 *
 * Drives the fingerprint sensor's chip-select GPIO high via TLMM.
 * Uses qsee_tlmm_* syscalls to configure and drive the GPIO.
 *
 * Ghidra decompilation shows:
 *   - qsee_tlmm_get_gpio_id(name, &id)
 *   - qsee_tlmm_config_gpio_id(id, {1, 3, 2})
 *   - qsee_tlmm_select_gpio_id_mode(id, 1)
 *   - qsee_tlmm_gpio_id_out(id, 1)   ; drive high
 *   - qsee_tlmm_release_gpio_id(id)
 * Each step checks the return value and logs on error.
 */
void gf_hw_cs_high(void)
{
    u32 gpio_id;
    u32 config[3] = {1, 3, 2};
    int ret;

    ret = qsee_tlmm_get_gpio_id("fp_cs", &gpio_id);
    if (ret != 0) return;
    ret = qsee_tlmm_config_gpio_id(gpio_id, config);
    if (ret != 0) return;
    ret = qsee_tlmm_select_gpio_id_mode(gpio_id, 1);
    if (ret != 0) return;
    ret = qsee_tlmm_gpio_id_out(gpio_id, 1);
    if (ret != 0) return;
    qsee_tlmm_release_gpio_id(gpio_id);
}

/*
 * gf_spi_write @ 0x6593c — 284 bytes, 111 instructions
 *
 * Writes a buffer to the fingerprint sensor over secure SPI.
 *
 * Arguments (from call-site analysis):
 *   r0 = buffer pointer (must be non-NULL)
 *   r1 = (unused/unknown)
 *   r2 = length
 *   r3 = length class selector (<=4, <=8, >8 for clock speed)
 *
 * Disassembly summary:
 *   - Stack canary setup
 *   - If r0 == NULL: error path (gf_ta_sprintf + log), return 0x3eb
 *   - Select SPI clock based on r3:
 *       r3 <= 4: 0x000ea600 (960000)
 *       r3 <= 8: 0x00493e00 (4800000)
 *       r3 > 8:  0x00927c00 (9600000)
 *   - Store clock to global, build xfer descriptor on stack:
 *       [sp+#4] = buf, [sp+#8] = len
 *   - blx #0xa8 (qsee_spi_write) with r0=handle, r1=&clock, r2=&xfer
 *   - If return != 0: error logging
 *   - Return 0 on success, error code on failure
 */
int gf_spi_write(const void *buf, u32 len, u32 len_class)
{
    u32 clock;
    gf_spi_xfer_t xfer;
    int ret;

    if (buf == NULL)
        return GF_ERROR_GENERIC;  /* 0x3eb */

    /* Clock selection based on transfer size class */
    if (len_class > 8)
        clock = GF_SPI_SPEED_FAST;
    else if (len_class > 4)
        clock = GF_SPI_SPEED_MEDIUM;
    else
        clock = GF_SPI_SPEED_SLOW;

    gf_spi_clock_speed = clock;
    xfer.buf = buf;
    xfer.len = len;

    ret = qsee_spi_write(gf_spi_handle, &gf_spi_clock_speed, &xfer);
    if (ret != 0)
        return ret;
    return 0;
}

/*
 * gf_spi_read @ 0x65a58 — 316 bytes, 120 instructions
 *
 * Reads a buffer from the fingerprint sensor over secure SPI using
 * full-duplex transfer.
 *
 * Arguments (from call-site analysis):
 *   r0 = tx buffer (command byte(s) to send)
 *   r1 = rx buffer (where to store received data)
 *   r2 = length
 *   r3 = length class selector (for clock speed)
 *
 * Disassembly summary:
 *   - Stack canary setup (larger frame: 0x60 bytes + NEON saves)
 *   - If r0 == NULL or r1 == NULL: error path, return 0x3eb
 *   - Zero the rx buffer first: cpl_memset(rx_buf + 1, 0, len - 1)
 *   - Select SPI clock (same thresholds as write)
 *   - Build full-duplex descriptor:
 *       [sp+#0x00] = tx_buf, [sp+#0x04] = tx_len(=1?)
 *       [sp+#0x0c] = rx_buf, [sp+#0x10] = rx_len
 *   - blx #0xb4 (qsee_spi_full_duplex)
 *   - If return != 0: error logging
 *   - Return 0 on success
 */
int gf_spi_read(const void *tx_buf, void *rx_buf, u32 len, u32 len_class)
{
    u32 clock;
    gf_spi_full_duplex_t xfer;
    int ret;

    if (tx_buf == NULL || rx_buf == NULL)
        return GF_ERROR_GENERIC;  /* 0x3eb */

    /* Pre-zero the receive buffer (except first byte).
     * Call at 0x65ad4: cpl_memset(rx+1, 0, len-1) */
    if (len > 1)
        cpl_memset((u8 *)rx_buf + 1, 0, len - 1);

    /* Clock selection */
    if (len_class > 8)
        clock = GF_SPI_SPEED_FAST;
    else if (len_class > 4)
        clock = GF_SPI_SPEED_MEDIUM;
    else
        clock = GF_SPI_SPEED_SLOW;

    gf_spi_clock_speed = clock;

    xfer.tx_buf = (void *)tx_buf;
    xfer.tx_len = 1;          /* First byte is the command */
    xfer.rx_buf = rx_buf;
    xfer.rx_len = len;

    ret = qsee_spi_full_duplex(gf_spi_handle, &gf_spi_clock_speed,
                                &xfer.tx_buf, &xfer.rx_buf);
    if (ret != 0)
        return ret;
    return 0;
}
