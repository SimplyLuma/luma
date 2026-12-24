/*
 * goodix_ta_qsee.h — QSEE syscall interface for Goodix fingerprint TA
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * The TA imports QSEE services through a PLT/GOT mechanism:
 *   - Thumb code executes `blx #0xNN` to a PLT stub (ARM mode)
 *   - The PLT stub loads the target address from a GOT entry
 *   - The runtime loader resolves GOT entries at TA load time
 *   - In the frozen image, all GOT entries for imports are zero
 *
 * The function prototypes below are inferred from call-site analysis
 * (register usage at blx instructions) and from the Goodix SPI Linux
 * driver reference. They are reconstructive estimates, not verified
 * against original headers.
 */

#ifndef GOODIX_TA_QSEE_H
#define GOODIX_TA_QSEE_H

#include "goodix_ta_types.h"

/* ---- Logging ---- */
void qsee_printf(const char *fmt, ...);
void qsee_log(const char *fmt, ...);

/* ---- Shared buffer management ---- */
int qsee_register_shared_buffer(void *buf, u32 size);
int qsee_prepare_shared_buf_for_secure_read(void *buf, u32 size);
int qsee_prepare_shared_buf_for_nosecure_read(void *buf, u32 size);
int qsee_deregister_shared_buffer(void *buf);

/* ---- SPI (secure SPI to fingerprint sensor) ---- */
/*
 * qsee_spi_open: opens a secure SPI channel.
 * Call site (gf_secspi_open @ 0x6563a): r0 = *(u32 *)spi_config_ptr
 * Returns 0 on success, non-zero error code on failure.
 */
int qsee_spi_open(u32 spi_config);

/*
 * qsee_spi_close: closes a secure SPI channel.
 * Call site (gf_secspi_close @ 0x656e0): r0 = *(u32 *)spi_handle_ptr
 */
int qsee_spi_close(u32 spi_handle);

/*
 * qsee_spi_write: writes a buffer over secure SPI.
 * Call site (gf_spi_write @ 0x6598a):
 *   r0 = spi_handle, r1 = &spi_xfer_desc, r2 = &data_desc
 * The transfer descriptor at [sp,#4] holds {buf_ptr, length}.
 * SPI clock is set via a global pointed to by GOT before the call:
 *   <=4 bytes: 960000 Hz, <=8 bytes: 4800000 Hz, >8 bytes: 9600000 Hz
 */
int qsee_spi_write(u32 spi_handle, void *xfer_desc, void *data_desc);

/*
 * qsee_spi_full_duplex: full-duplex SPI transfer.
 * Call site (gf_spi_read @ 0x65b10):
 *   r0 = spi_handle, r1 = &spi_config, r2 = &tx_desc, r3 = &rx_desc
 */
int qsee_spi_full_duplex(u32 spi_handle, void *config, void *tx_desc, void *rx_desc);

/* ---- GPIO/TLMM ---- */
int qsee_tlmm_get_gpio_id(const char *gpio_name, u32 *gpio_id_out);
int qsee_tlmm_config_gpio_id(u32 gpio_id, u32 *config);
int qsee_tlmm_select_gpio_id_mode(u32 gpio_id, u32 mode);
int qsee_tlmm_gpio_id_out(u32 gpio_id, u32 value);
int qsee_tlmm_release_gpio_id(u32 gpio_id);

/* ---- Time ---- */
u64 qsee_get_uptime(void);

/* ---- Random ---- */
int qsee_get_random_bytes(u8 *buf, u32 len);

/* ---- Crypto ---- */
int qsee_hmac(u32 algo, const u8 *key, u32 key_len,
              const u8 *data, u32 data_len, u8 *mac_out, u32 *mac_len);

/* ---- Memory ---- */
/*
 * qsee_malloc: allocate secure memory.
 * Call site (gf_malloc @ 0x671ac): r0 = size (from caller's r0)
 * Returns pointer in r0, or 0 on failure.
 */
void *qsee_malloc(u32 size);

/*
 * qsee_free: free secure memory.
 * Reached from gf_free @ 0x67224 via Thumb->ARM veneer at 0x16c7b0
 * -> PLT 0xfc -> GOT 0x4d3060 (relocation 21, symbol 859 "qsee_free").
 * The GOT entry is zero in the frozen image; the runtime loader resolves it.
 * Prototype inferred: void qsee_free(void *ptr)
 *   r0 = pointer to free (forwarded from gf_free's r0)
 * External semantics, side effects, and implementation are NOT recovered.
 */
void qsee_free(void *ptr);

/* ---- Secure file system (SFS) ---- */
int qsee_sfs_open(const char *path, u32 flags, u32 *handle);
int qsee_sfs_read(u32 handle, void *buf, u32 len);
int qsee_sfs_write(u32 handle, const void *buf, u32 len);
int qsee_sfs_close(u32 handle);
int qsee_sfs_seek(u32 handle, i32 offset, u32 whence);
int qsee_sfs_getSize(u32 handle, u32 *size);
int qsee_sfs_rm(const char *path);
int qsee_sfs_mkdir(const char *path);
int qsee_sfs_rmdir(const char *path);

/* ---- Secure storage (FTS — File Trust Service) ---- */
int qsee_fts_read_file(const char *path, void *buf, u32 len);
int qsee_fts_write_file(const char *path, const void *buf, u32 len);
int qsee_fts_remove_file(const char *path);
int qsee_fts_integrity_verify(const char *path);
int qsee_fts_encrypt(void *ctx, const void *in, void *out, u32 len);
int qsee_fts_decrypt(void *ctx, const void *in, void *out, u32 len);
int qsee_fts_integrity_protect(const char *path);

/* ---- Cipher ---- */
int qsee_cipher_init(u32 algo, void **ctx);
int qsee_cipher_set_param(void *ctx, u32 param, const void *value, u32 len);
int qsee_cipher_encrypt(void *ctx, const void *in, void *out, u32 len);
int qsee_cipher_decrypt(void *ctx, const void *in, void *out, u32 len);
int qsee_cipher_free_ctx(void *ctx);

/* ---- RSA / BigInt ---- */
int qsee_rsa_decrypt(void *ctx, const u8 *in, u32 in_len, u8 *out, u32 *out_len);
int qsee_rsa_encrypt(void *ctx, const u8 *in, u32 in_len, u8 *out, u32 *out_len);
int qsee_BIGINT_read_unsigned_bin(void *bigint, const u8 *buf, u32 len);

/* ---- Misc ---- */
void qsee_spin(u32 usec);
int qsee_read_serial_num(u8 *buf, u32 len);
int qsee_request_service(u32 service_id, void *req, void *resp);
int qsee_bulletin_board_post(u32 id, const void *data, u32 len);
int qsee_bulletin_board_read(u32 id, void *data, u32 *len);
int qsee_decapsulate_inter_app_message(void *msg, void *out);
int qsee_encapsulate_inter_app_message(void *msg, void *out);

/* ---- Fatal error ---- */
void qsee_err_fatal(u32 code);  /* does not return */

#endif /* GOODIX_TA_QSEE_H */
