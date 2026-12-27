#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# usage: build-kernel.sh PIXEL9 OUT
# The phone's kernel, same source and options, able to run in a virtual
# machine: PCI, UFS over PCI, a display, an emulated USB port and a battery,
# and without the phone's built-in device tree and command line.
set -euo pipefail
pixel9=$1 out=$2 w=${W:-/dev/shm/phone-install-vm}
branch=${PROBE_BRANCH:-luma/tokay-arm5}
rm -rf "$w"; mkdir -p "$w" "$out"; trap 'rm -rf "$w"' EXIT
git clone -q --no-hardlinks --branch "$branch" "$pixel9/source/linux-zumapro" "$w/src"
export SOURCE_DATE_EPOCH=$(git -C "$w/src" show -s --format=%ct HEAD)
export KBUILD_BUILD_TIMESTAMP="@$SOURCE_DATE_EPOCH" KBUILD_BUILD_USER=luma KBUILD_BUILD_HOST=vm
make="make -s -C $w/src O=$w/build ARCH=arm64 LLVM=1"
mkdir -p "$w/build"; cp "$pixel9/candidates/luma-tokay-arm10-dev/.config" "$w/build/.config"
"$w/src/scripts/config" --file "$w/build/.config" --disable USB_FUNCTIONFS --disable LUMA_EMBEDDED_DTB --disable CMDLINE_FORCE --set-str CMDLINE "" \
	--set-str INITRAMFS_SOURCE "" --enable BLK_DEV_INITRD --enable RD_ZSTD --enable PCI_HOST_GENERIC --enable SCSI_UFSHCD_PCI \
	--enable DRM_BOCHS --enable USB_DUMMY_HCD --enable TEST_POWER --enable VIRTIO_MENU --enable VIRTIO_PCI --enable VIRTIO_FS \
	--enable VIRTIO_NET --enable HW_RANDOM_VIRTIO --enable RTC_DRV_PL031 --enable SERIAL_AMBA_PL011 --enable SERIAL_AMBA_PL011_CONSOLE \
	--enable ARM_PSCI_FW --enable GPIO_PL061 --enable POWER_RESET_GPIO
$make olddefconfig
for want in PCI_HOST_GENERIC SCSI_UFSHCD_PCI DRM_BOCHS USB_DUMMY_HCD TEST_POWER VIRTIO_FS SERIAL_AMBA_PL011_CONSOLE USB_CONFIGFS_F_FS FB_DEVICE; do
	grep -q "^CONFIG_$want=y" "$w/build/.config" || { echo "not built in: $want" >&2; exit 1; }
done
$make -j"${JOBS:-16}" Image
cp "$w/build/arch/arm64/boot/Image" "$w/build/.config" "$out/"
git -C "$w/src" rev-parse HEAD > "$out/COMMIT"
