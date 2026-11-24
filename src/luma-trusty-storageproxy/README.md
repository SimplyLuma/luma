# luma-trusty-storageproxy

AOSP's Trusty secure-storage proxy (`storageproxyd`), built for Luma hosts.
Trusty's storage service, and through it the KeyMint TA, keeps its state
through this proxy: RPMB through the UFS RPMB well-known LUN (`-t ufs -r /dev/sgN`),
and files under a data root or mapped partitions (`-f`).

The upstream C sources are fetched at a pinned commit (`./fetch-upstream.sh`,
checked against `upstream.sha256`) and compiled unchanged. Luma adds only
shims for Android-only headers:

- `log/log.h` sends messages to stderr;
- `hardware_legacy/power.h` uses `/sys/power/wake_lock`;
- the binder thread pool, properties and libcap are dropped;
- `linux/uio.h` and `scsi/scsi_proto.h` are mapped onto the glibc headers;
- `libgen.h` gives `dirname()` Bionic semantics. glibc's version would truncate
  the path that `storage.c` opens next.

`luma_compat.c` reports Android's userdata checkpoint and GSI as absent and makes
the slow-request watchdog a no-op.

    ./fetch-upstream.sh && make && make check

Run it with the same partitions and RPMB device the stock Android uses on that
phone (see docs/design/keymint-broker.md). Take a read-only backup of those
partitions first.
