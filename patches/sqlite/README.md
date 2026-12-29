# sqlite patches

Applied by `0000-luma-fedora-spec.patch` (to Fedora's 3.51.2-3 spec with its CVE
patches, release `.luma.N`); built by `scripts/packages/build-sqlite.sh`.

| Change | Origin | Why |
|---|---|---|
| No `SQLITE_DISABLE_DIRSYNC` (0000) | Luma | Fedora sets it since 2007 (rhbz#237427, a live image's file system). SQLite then never syncs the folder of a `-journal` or `-wal`. On btrfs a power cut within about 30 s can bring a deleted one back, and SQLite writes its old pages over newer ones. |
| 0001 | Upstream 3.51.3 (check-in 5aadfbbdd8; test 30494b717c) | The WAL-reset fix (https://sqlite.org/wal.html): a checkpoint and a writer that restarts the WAL at the same moment could damage the database. All versions from 3.7.0 to 3.51.2. |

Power cuts (SIGKILL of a VM that writes on btrfs, the database opened and closed
several times a second): 18 of 100 left a damaged database with Fedora's library,
0 of 700 without the switch.

Why not 3.51.3: Fedora 44 stays on 3.51.2 and patches it. On the same version its
next CVE patches apply here unchanged.

`compile-options.txt` is what Fedora's 3.51.2-3 lists (both CPUs) minus
`DISABLE_DIRSYNC`; the build compares the packaged library with it.

`scripts/os/lib/sqlite_dirsync.py` looks for the switch in every SQLite of the
image, the Flatpak runtime and an app of ours, bundled copies included.

Return to Fedora's package once it builds without the switch and carries 3.51.3
or later.
