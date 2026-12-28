<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Kernel Interface Specification

## /dev/goodix_fp — Sensor Control Device

A misc device (mode 0600) providing power, reset, and IRQ management for the
Goodix GF3626 sensor. SPI communication is secure-world only; this device
never transfers image data.

**Device tree compatible**: `goodix,gf3626`

### Ioctls (magic 'g' = 0x67)

| Ioctl | Number | Direction | Description |
|-------|--------|-----------|-------------|
| `GF_IOC_INIT` | 0 | _IOR(u8) | Returns netlink protocol number (25) |
| `GF_IOC_EXIT` | 1 | _IO | No-op (ABI compat) |
| `GF_IOC_RESET` | 2 | _IO | Pulse reset GPIO (5-6ms high, 3-4ms low) |
| `GF_IOC_ENABLE_IRQ` | 3 | _IO | Enable IRQ forwarding |
| `GF_IOC_DISABLE_IRQ` | 4 | _IO | Disable IRQ forwarding |
| `GF_IOC_ENABLE_SPI_CLK` | 5 | _IOW(u32) | Enable SPI clock (no-op in TEE mode) |
| `GF_IOC_DISABLE_SPI_CLK` | 6 | _IO | Disable SPI clock (no-op) |
| `GF_IOC_ENABLE_POWER` | 7 | _IO | Regulator on + 30ms settle + reset |
| `GF_IOC_DISABLE_POWER` | 8 | _IO | Regulator off |
| `GF_IOC_POWER_RESET` | 17 | _IO | Power cycle the sensor |

### File Operations

- `read()`: Blocks until a new IRQ arrives, returns `u32` IRQ count.
  With `O_NONBLOCK`, returns `EAGAIN` if no new IRQ.
- `poll()`: Returns `EPOLLIN` when the IRQ count changes.
- `open()`: First open claims the device; brings up GPIO/IRQ.
- `release()`: Last close power-cycles the sensor.

### Sensor Bring-Up Sequence

All under a **single** `open()` (closing the fd power-cycles the part):

```
1. ioctl(fd, GF_IOC_ENABLE_POWER)     // regulator on
2. ioctl(fd, GF_IOC_RESET)             // reset pulse
3. usleep(20000)                       // 20ms settle
4. ioctl(fd, GF_IOC_ENABLE_SPI_CLK, 1) // SPI clock on
5. usleep(500000)                      // ~500ms sensor boot
6. ioctl(fd, GF_IOC_ENABLE_IRQ)        // enable IRQ forwarding
```

### Sysfs

- `wake`: Enable/disable IRQ wake (write "1" or "0")
- `firmware_name`: TA firmware name (read-only)

### Netlink (Optional, Legacy)

Protocol 25 pushes a `u32` event per IRQ. **Deprecated** — use `poll()` instead.
Protocol 25 is squatted and will not survive mainline review.

---

## /dev/tee0 + /dev/teepriv0 — TEE Transport

Provided by the mainline TEE subsystem with the qcom_qseecom driver
(impl_id = 5 = `TEE_IMPL_ID_QSEECOM`).

### /dev/tee0 (client context)

Used for: version query, shared memory allocation, session open/close,
command invocation.

### /dev/teepriv0 (privileged context)

Used for: TA loading (triggers `request_firmware("goodixfp.mdt")`),
supplicant listener registration. Requires `CAP_SYS_ADMIN`.

### Key Ioctls (magic 0xa4)

| Ioctl | Number | Argument | Description |
|-------|--------|----------|-------------|
| `TEE_IOC_VERSION` | 0 | `tee_ioctl_version_data` (12B) | Query TEE version; impl_id must be 5 |
| `TEE_IOC_SHM_ALLOC` | 1 | `tee_ioctl_shm_alloc_data` (16B) | Allocate shared memory; returns fd |
| `TEE_IOC_OPEN_SESSION` | 2 | `tee_ioctl_buf_data` → `tee_ioctl_open_session_arg` | Open session to TA |
| `TEE_IOC_INVOKE` | 3 | `tee_ioctl_buf_data` → `tee_ioctl_invoke_arg` | Invoke TA command |
| `TEE_IOC_CLOSE_SESSION` | 5 | `tee_ioctl_close_session_arg` (bare u32) | Close session |
| `TEE_IOC_SUPPL_RECV` | 6 | `tee_ioctl_buf_data` → `tee_iocl_supp_recv_arg` | Receive supplicant request |
| `TEE_IOC_SUPPL_SEND` | 7 | `tee_ioctl_buf_data` → `tee_iocl_supp_send_arg` | Send supplicant response |

**Critical**: The ioctl number encodes the argument size. A wrong size causes
`-EINVAL` before any argument is read (the kernel switches on the whole word).

### Session Open (TA Load)

```
// Privileged load (triggers request_firmware)
shm_name_p = SHM_ALLOC(fd_priv, 64); memcpy(shm, "goodixfp\0", 9);
load_session = OPEN_SESSION(fd_priv, {
    uuid = 0,
    num_params = 1,
    params[0] = { MEMREF_INPUT, a=0, b=9, c=shm_name_p_id }
});

// Client session
shm_name_c = SHM_ALLOC(fd_client, 64); memcpy(shm, "goodixfp\0", 9);
session = OPEN_SESSION(fd_client, {
    uuid = 0,
    num_params = 1,
    params[0] = { MEMREF_INPUT, a=0, b=9, c=shm_name_c_id }
});
```

### Command Invocation

```
// Stage request in shared memory window
win[0:64] = milan_header(cmd_id, seq, entry_type, payload_len);
win[0x1000:] = payload;

// Invoke with 4 params
arg = {
    func = 0,              // MUST be 0; cmd id travels in header
    session = session_id,
    num_params = 4,
    params = {
        { MEMREF_INPUT,  a=0,      b=64,  c=shm_win },  // req header
        { MEMREF_OUTPUT, a=0x40,   b=64,  c=shm_win },  // rsp header
        { VALUE_INPUT,   a=0,      b=4,   c=0 },        // kernel patches phys
        { MEMREF_INOUT,  a=0x1000, b=n,   c=shm_win },  // payload
    }
};
ioctl(fd_client, TEE_IOC_INVOKE, &arg);

// Fold response header back
memcpy(win[0:64], win[0x40:0x80], 64);
status = *(u32*)(win + 0x1c);
```

### Shared Memory Window Layout

| Offset | Size | Content |
|--------|------|---------|
| +0x0000 | 64 | Request header (Milan transport header) |
| +0x0040 | 64 | Response header (folded over [0:64] after invoke) |
| +0x1000 | n | Payload (IN/OUT) |

Recommended window size: `0x1000 + 0xC0000` (payload 0xC0000 for dump commands).
Minimum for basic operations: `0x1000 + 0x50000` (irq_capture buffer).

### Supplicant Registration

```
// Per listener (e.g., 0x0a for file service, 0x7000 for GPFS)
shm = SHM_ALLOC(fd_priv, listener_size);
mmap(shm);

OPEN_SESSION(fd_priv, {
    uuid = 0,
    num_params = 2,
    params[0] = { VALUE_INPUT,  a=listener_id, b=0, c=0 },
    params[1] = { MEMREF_INOUT, a=0, b=listener_size, c=shm_id },
});

// Serve loop (blocking)
while (running) {
    memset(shm, 0, listener_size);           // zero BEFORE recv
    ioctl(fd_priv, TEE_IOC_SUPPL_RECV, &recv_arg);
    // recv_arg.func = listener_id, params[0].a = req_gen
    dispatch_request(shm);
    write_response(shm);
    ioctl(fd_priv, TEE_IOC_SUPPL_SEND, { ret=0, params[0]={VALUE_OUTPUT, a=req_gen} });
}
```

**Critical**: `SUPPL_SEND` must echo the `req_gen` from `SUPPL_RECV` or the
reply is silently dropped (`-ESTALE`).
