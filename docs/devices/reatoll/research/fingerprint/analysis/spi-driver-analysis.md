<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Goodix Fingerprint SPI Driver & Firmware/TA Analysis

## 1. SPI Driver Architecture

Two modes, two driver shapes:
- **REE mode** (gf_spi_tee.c, MediaTek lineage, ~2631 lines): OS does imaging, full SPI transfers, read() returns frames
- **TEE mode** (gf_spi.c, Qualcomm lineage, ~1114 lines): TA does imaging, driver only does power/reset/IRQ, no SPI transfers

The Qualcomm-lineage gf_spi.c never touches the SPI bus. It owns only: vdd regulator, reset-gpios, interrupts, firmware-name DT property.

### Probe/remove flow
- gf_init(): register_chrdev + class_create + platform_driver_register + netlink_init (protocol 25)
- gf_probe(): device_create "goodix_fp", input_allocate_device, fb_register_client, wake_lock_init
- gf_open(): first open does gf_parse_dts + irq_setup (request_threaded_irq RISING|ONESHOT, enable_irq_wake)
- gf_release(): last close does irq_cleanup + gf_cleanup

### Ioctl interface (magic 'g')
GF_IOC_INIT(0), EXIT(1), RESET(2), ENABLE_IRQ(3), DISABLE_IRQ(4), ENABLE_SPI_CLK(5), DISABLE_SPI_CLK(6), ENABLE_POWER(7), DISABLE_POWER(8), INPUT_KEY_EVENT(9), ENTER_SLEEP_MODE(10), GET_FW_INFO(11), REMOVE(12), CHIP_INFO(13), NAV_EVENT(14), POWER_RESET(17), WAKELOCK_TIMEOUT_ENABLE(18), WAKELOCK_TIMEOUT_DISABLE(19), CLEAN_TOUCH_FLAG(20)

Four ioctls a client actually needs: ENABLE_POWER(7) -> RESET(2) -> ENABLE_SPI_CLK(5) -> ENABLE_IRQ(3)

### Netlink interface
Protocol 25 (squatted). Kernel gf_irq() -> sendnlmsg(GF_NET_EVENT_IRQ=1) -> userspace poll/recv -> send GF_CMD_IRQ (1016) to TA. Message says only THAT an IRQ happened; WHAT happened is learned via GF_CMD_IRQ.

## 2. SPI Protocol (from ta_decomp.c)

### Register write frame (gf_milan_secspi_write_bytes @ 0x56fdc)
Byte 0: 0xF0 (write prefix); Byte 1-2: addr BE; Byte 3-4: len BE (word count); Byte 5+: data. Retried 3x.

### Register read frame (FUN_00057178 @ 0x57178)
Phase 1 (MOSI, 3B): [0xF0][addr_hi][addr_lo]
Phase 2 (full-duplex): [0xF1][dummy][data...] (len+1 bytes). Retried 3x. 16-bit reads byte-swapped.

### SPI constants
GF_SPI_CMD_WRITE=0xF0, GF_SPI_CMD_READ=0xF1, GF_REG_FRAME_DATA=0x8140, GF_SPI_RETRY=3

## 3. Sensor Register Interface
0x8140: Frame data + status (frame-ready bit) — REE read path
TA-side: gf_sensor_init@0x15d2c, gf_hw_detect_sensor@0x40450, gf_milan_chip_init@0x40ec8, gf_milan_get_image@0x4addc, gf_hw_clear_irq@0x4d1c4, gf_hw_get_irq_type@0x4ebb0

## 4. Firmware Analysis (fp_decomp.c — Android HAL)

### Init sequence (gf_hal_open @ 0x135ec0)
1. open("/dev/goodix_fp")
2. ioctl(GF_IOC_ENABLE_POWER)
3. ioctl(GF_IOC_RESET)
4. gf_ca_open_session() -> QSEECom_start_app("gfenu")
5. gf_hal_control_spi_clock(1) -> ioctl(GF_IOC_ENABLE_SPI_CLK)
6. gf_ca_invoke_command(1, 1000, buf, 0x208) -> DETECT_SENSOR, retry 4x
7. gf_hal_control_spi_clock(0)
8. memcpy(chip_info, buf+0x60, 0x1a0)
9. vtable->init(): INIT(1001,0x158), [DOWNLOAD_CFG(1004)], INIT_FINISHED(1005,100)
10. gf_hal_device_enable(): ioctl(GF_IOC_INIT), pthread_create(netlink_recv), ioctl(GF_IOC_ENABLE_IRQ)

### TA command transport (gf_ca_invoke_command @ 0x159cf8)
128-byte request header: +0 payload PhysAddr, +8 token, +12 class (1=normal,2=CA,3=factory,4=dump), +16 timestamp, +24 logdump_level, +32 cmd, +36 payload_len
Response: status u32 at +128, aux u32 at +132
Transport: QSEECom_send_modified_cmd(req=0x80, rsp=0x40)

### Image capture flow
finger touch -> sensor IRQ -> kernel netlink -> HAL gf_hal_irq() -> gf_ca_invoke_command(1, 1016, payload, 327624) -> TA decodes IRQ, captures image -> returns mask@+100, operation@+104, nav@+136 -> HAL drains re-issuing GF_CMD_IRQ up to 12x until mask==0

IRQ payload = 327,624 bytes (~320 KiB). Control block: GF_IRQ_CTRL_MODE=327049, GF_IRQ_CTRL_SIZE=327096, GF_IRQ_CTRL_ARM=327616, GF_IRQ_RSP_MASK=100, GF_IRQ_RSP_OP=104, GF_IRQ_RSP_NAV=136, GF_ENROL_GROUP_OFF=0x4FCE4, GF_ENROL_FINGER_OFF=0x4FCE8, GF_ENROL_REMAIN_OFF=0x4FCEC

IRQ bitmask: 1=FINGER_DOWN, 2=FINGER_UP, 7=IMAGE, 8=RESET, 10=ONE_FRAME_DONE, 14=FDT_REVERSE, 15=NAV, 31=ERR_CHECKSUM
Auth verdict: payload+0x0C == 0 -> match; == 1064 -> MATCH_FAIL_AND_RETRY

## 5. TA Analysis (ta_decomp.c)

### Entry point
CElfFile_invoke @ 0x7bb68 -> FUN_0007bea4 @ 0x7bea4 (GP dispatcher) -> gf_ta_router_init @ 0x7b944 -> gf_ta_route_command @ 0x7ba00

### Command classes
1=Normal biometric, 2=CA-level (HMAC key), 3=Factory test, 4=Image/template dump

### State machine (gf_state_* @ 0x72e74)
18 modes (0-17), gf_state_is_authenticate(op): op-1 < 4 (ops 1,2,3,4), 105 commands (1000-1104), 120 errors (1000-1119)

### IRQ handlers
gf_irq@0x6ce1c, gf_irq_enroll@0x6b740, gf_irq_authenticate@0x6bd7c, gf_irq_process_test@0x717dc

### Enroll/auth flow
ENROLL(1007): validate hw_auth_token_t@+110 (69B) -> arm enroll mode
IRQ(1016) enroll: FINGER_DOWN -> capture -> preprocess -> quality check; accept -> samples_remaining-- @ +0x4FCEC; done -> group_id@+0x4FCE4, finger_id@+0x4FCE8
SAVE(1012): group@+100, finger@+104 -> seal template -> GPFS write
AUTHENTICATE(1010): group@+100 -> arm auth (one-shot)
IRQ(1016) auth: capture -> match -> verdict@+0x0C (0=match, 1064=retry)

### Secure storage
fts_* -> qsee_fts_* -> qsee_sfs_* -> listener 10 (0x000A, buf 0x5000, plain POSIX FS, ops 0x202-0x21D) + listener 28672 (0x7000, buf 0x7E000, GPFS sealed objects, ops 0-12)
Object format: file_size == first_u32 + 0x34
Files: finger_0_<fid>.so (~120KB), gf_calibration.so (~23KB), gf_nav_base.so, gf_otp_info.so (116B), gf_fdt_base.so (80B), auth_token_0.so (70B)

## 6. REE vs TEE Comparison

| Aspect | REE (direct SPI) | TEE (QSEECom) |
|---|---|---|
| Kernel driver | ~2631 lines, full SPI | ~1114 lines, power/reset/IRQ only |
| Image path | Sensor -> kernel -> userspace | Sensor -> TA only |
| Matching | Userspace/kernel | Inside TA |
| Templates | Plain files | Sealed, device-bound, opaque |
| Bus | spi_driver | platform_driver |
| IRQ | Kernel decodes | Kernel forwards, TA decodes |
| Secure storage | Not needed | 2 listener services mandatory |

## 7. Reusable Patterns for Clean Mainline Driver

### Keep
- DT binding: compatible = "goodix,gf3626", interrupts, firmware-name
- Bring-up: regulator -> reset pulse (3-5ms) -> settle (10-20ms) -> enable IRQ; usleep_range()
- IRQ: request_threaded_irq(IRQF_TRIGGER_RISING|IRQF_ONESHOT) + enable_irq_wake()

### Replace
| Downstream | Mainline |
|---|---|
| Netlink protocol 25 (squatted) | Input subsystem event or poll-able chardev |
| 15-20 vendor ioctls | 4 functional ioctls or sysfs/debugfs |
| Hand-rolled chrdev | miscdevice |
| Raw GPIO numbers | gpiod API |
| wake_lock | pm_wakeup_event() |
| fb notifier | drm_panel_follower |
| msleep() for short waits | usleep_range() |
