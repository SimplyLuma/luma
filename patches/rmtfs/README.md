# rmtfs FP6 compatibility patch

`0001-storage-add-fp6-modem-study.patch` is a faithful one-line backport of
upstream commit `27b3a6f00f121a0f8195e25c40faf97b57e2cec1` onto v1.1.1. It adds
the remote-storage path requested by the Milos/SM7635 Fairphone 6 modem and
maps it to the existing `study` partition label.

The patch is applied to Fedora 44's `rmtfs-1.1.1` source. It does not create,
copy, resize, mount, read, or write the partition. Runtime `rmtfs -r -P -s`
retains read-only partition backing with in-memory shadow writes.

`0003-fp6-persist-modemst-only.patch` adds a tightly guarded `-W` recovery
mode. It can write only block devices labelled `modemst1` and `modemst2` when
each is exactly 10 MiB; `-r -P` are mandatory and a custom storage root is
forbidden. The systemd service deliberately does not use `-W`. A recovery tool
must stop the modem, start the writable instance for the bounded operation,
stop it, restore normal `rmtfs -r -P -s`, and only then restart the modem or
shut down. Leaving `-W` active during shutdown is unsafe because late modem
writes can overwrite the recovered state.

Upstream: <https://github.com/linux-msm/rmtfs/commit/27b3a6f00f121a0f8195e25c40faf97b57e2cec1>

## Realme 6 Pro (reatoll)

`reatoll/0001-reatoll-oem-nv-shadow.patch` and
`reatoll/0002-reatoll-oem-partion-synthesis.patch` adapt upstream v1.3 for the
Realme 6 Pro (SM7125). They are applied to the pristine linux-msm/rmtfs v1.3
tarball (sha512 0cd4dfe00e9a679563a631d8f28f7336c79b016e0c15f1bf20529243944b86b31a01a82a0ddb244d13aafbf04fc31ea9d82d8055d49d843cfba0739f7a802e95)
by `scripts/mobile/build-rmtfs-reatoll.sh`, which builds the `rmtfs-reatoll`
RPM. The installed service stays the base `rmtfs.service` with the shipped
`rmtfs.service.d/10-oppostanvbk.conf` drop-in:
`ExecStart=/usr/sbin/rmtfs-reatoll -P -s -v`.

### Read/write audit

The service runs without `-r`, so the standard modem partitions
(modemst1/modemst2, fsc, fsg, study, tunning) are served read-write from their
block devices, exactly like the stock Android `rmt_storage` daemon: the modem
reads and persists its settings there. Nothing in this patch set changes how
those partitions are served.

The Oppo/Realme OEM NV backup partitions carry device identity (the NV/IMEI
backups) and are served from a RAM shadow instead:

| request              | partition    | mode                                |
|----------------------|--------------|-------------------------------------|
| /oem/nvbk/static     | oppostanvbk  | RAM shadow                          |
| /oem/nvbk/dynamic    | oppodycnvbk  | RAM shadow                          |
| /oppo/oem_partion    | oppodycnvbk  | RAM shadow + synthesized response   |

Reads: `fd_open()` copies the whole partition into a RAM buffer once per open
request (`storage_populate_shadow_buf`, opened O_RDONLY only for that copy)
and keeps no descriptor; every modem read is served from that copy. Writes:
`storage_pwrite()` appends to the RAM buffer only and `storage_sync()` is a
no-op; there is no code path that writes the oppo* block devices.
`RMTFS_OEM_WRITABLE=1` disables the shadow as a testing escape hatch; the
shipped unit never sets it.

### /oppo/oem_partion synthesis (0002)

The stock modem firmware requests `/oppo/oem_partion` and expects the daemon
to fill the modem-allocated DMA buffer with a synthesized image:
`[16-byte header, 0x5a magic][oppodycnvbk container unit, 78336 B]
[oppostanvbk container unit, 80896 B][400-byte trailer]`. The trailer carries
the `dev4` device id at +0x188, which gates the factory-signed IMEI record
boot-restore path (NV item 550).

The image is built once, on the first modem request, from:
- `dev4`: the first 4 raw bytes of `/sys/devices/soc0/serial_number`
  (exactly the Android `rmt_storage` semantics); `RMTFS_OEM_DEV4` overrides
  for testing.
- the dyc/sta container units: 78336/80896-byte slices of the
  oppodycnvbk/oppostanvbk partitions at offset 0x200, each read once with
  `pread` from an O_RDONLY descriptor (`RMTFS_OEM_DYC`/`RMTFS_OEM_STA`
  override; fallback files `/var/lib/rmtfs/oem_{dyc,sta}_unit.bin` when the
  partitions are not reachable).

The synthesized image is copied into the modem-allocated DMA buffer through the
normal rmtfs shared-memory path (`rmtfs_mem_write`, the same path every
served file uses) and never touches disk. Verified live on the target phone:
the journal shows both container units served from the partitions at 0x200,
dev4 taken from the SoC serial, the full 159648-byte iovec accepted by the
modem, and the device IMEI restored on boot.
