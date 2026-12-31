#!/bin/sh
# SPDX-License-Identifier: BSD-3-Clause
# Build and run the diag-router QRTR unit tests (H4 dci_cmd_fd drain fix).
# Needs: a C compiler and the libqrtr + kernel UAPI headers (qrtr-devel),
# e.g. inside the Luma kitbuilder chroot.  Build artifacts go to a temp dir
# and are removed on exit, so the source tree stays clean.
set -eu
cd "$(dirname "$0")"

for h in /usr/include/libqrtr.h /usr/include/linux/qrtr.h; do
	if [ ! -f "$h" ]; then
		echo "error: missing header $h" >&2
		echo "install qrtr-devel + kernel-headers, or run inside the kitbuilder chroot" >&2
		exit 1
	fi
done

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

${CC:-cc} -DHAS_LIBQRTR=1 -Wall -g -O2 -o "$tmp/test_dci_drain" test_dci_drain.c
"$tmp/test_dci_drain"
