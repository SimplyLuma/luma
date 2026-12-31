<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# hexagonrpc patches for the reatoll device repository

These five patches apply in sequence (`0001` through `0005`) to the
linux-msm/hexagonrpc upstream commit
`598b591ae9da6a6cfe2ca5ea78998019ca6395ea` (tarball SHA-256
`05181d130f1e3a3f4c368be606a627562f7abd972c5efff92a21d66d35a2fe51`,
<https://github.com/linux-msm/hexagonrpc/archive/598b591ae9da6a6cfe2ca5ea78998019ca6395ea.tar.gz>).
They are the linux-msm/hexagonrpc pull request #27 stack (author: Fady)
and add the hexagonfs write paths, the apps_std file API, the listener
fixes for long input buffers, the sensors registry parent directory
mapping, and the descriptor lifetime fixes the sensors protection domain
needs to read and write the SSC registry.

`0005` depends on the changes from `0001`–`0004`; the patches must be
applied in order. `scripts/packages/build-hexagonrpcd.sh` verifies the
full series applies cleanly (including in `--dry-run` and `--stage-only`
mode) before invoking `rpmbuild`.

The systemd units, the udev rule, and the sysusers fragment that the
`hexagonrpcd` RPM ships alongside the patched daemon live in
`src/hexagonrpcd/`; their provenance is documented in each file's header.
