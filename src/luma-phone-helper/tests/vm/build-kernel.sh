#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# usage: build-kernel.sh PIXEL9 OUT [x86_64]
# The phone's kernel, same source and options, able to run in a virtual
# machine: PCI, UFS over PCI, a display, an emulated USB port, one whose cable
# is a network connection (usbip), and a battery,
# and without the phone's built-in device tree and command line. With x86_64:
# the same source with that machine's default options, for the fast tests.
set -euo pipefail
pixel9=$1 out=$2 arch=${3:-arm64} w=${W:-/dev/shm/phone-install-vm}
branch=${PROBE_BRANCH:-luma/tokay-arm5}
rm -rf "$w"; mkdir -p "$w" "$out"; trap 'rm -rf "$w"' EXIT
git clone -q --no-hardlinks --branch "$branch" "$pixel9/source/linux-zumapro" "$w/src"
# Taking a gadget off usbip's controller while the cable is in must not end in
# a fault: there is no driver left to tell.
sed -i 's/if (udc->connected && udc->driver->disconnect)/if (udc->connected \&\& udc->driver \&\& udc->driver->disconnect)/' "$w/src/drivers/usb/usbip/vudc_dev.c"
grep -q 'udc->connected && udc->driver && ' "$w/src/drivers/usb/usbip/vudc_dev.c"
export SOURCE_DATE_EPOCH=$(git -C "$w/src" show -s --format=%ct HEAD)
export KBUILD_BUILD_TIMESTAMP="@$SOURCE_DATE_EPOCH" KBUILD_BUILD_USER=luma KBUILD_BUILD_HOST=vm
make="make -s -C $w/src O=$w/build ARCH=$arch LLVM=1"
mkdir -p "$w/build"
if [ "$arch" = x86_64 ]; then
	$make x86_64_defconfig kvm_guest.config
	"$w/src/scripts/config" --file "$w/build/.config" --enable VIRTIO_PCI --enable FUSE_FS --enable VIRTIO_FS --enable VIRTIO_NET --enable SCSI_UFSHCD \
		--enable SCSI_UFSHCD_PCI --enable SCSI_UFS_BSG --enable BLK_DEV_LOOP --enable EXT4_FS --enable EXT4_FS_SECURITY --enable CONFIGFS_FS --enable USB_GADGET \
		--enable USB_CONFIGFS --enable USB_CONFIGFS_F_FS --enable USB_DUMMY_HCD --enable USBIP_CORE --enable USBIP_VUDC --enable RD_ZSTD --enable MAGIC_SYSRQ
	$make olddefconfig
	for want in VIRTIO_FS VIRTIO_NET SCSI_UFSHCD_PCI USB_CONFIGFS_F_FS USBIP_VUDC USB_DUMMY_HCD BLK_DEV_LOOP EXT4_FS_SECURITY; do
		grep -q "^CONFIG_$want=y" "$w/build/.config" || { echo "not built in: $want" >&2; exit 1; }
	done
	$make -j"${JOBS:-16}" bzImage
	cp "$w/build/arch/x86/boot/bzImage" "$out/Image.x86_64"
	exit
fi
cp "$pixel9/candidates/luma-tokay-arm10-dev/.config" "$w/build/.config"
"$w/src/scripts/config" --file "$w/build/.config" --disable USB_FUNCTIONFS --disable LUMA_EMBEDDED_DTB --disable CMDLINE_FORCE --set-str CMDLINE "" \
	--set-str INITRAMFS_SOURCE "" --enable BLK_DEV_INITRD --enable RD_ZSTD --enable PCI_HOST_GENERIC --enable SCSI_UFSHCD_PCI \
	--enable DRM_BOCHS --enable USB_DUMMY_HCD --enable TEST_POWER --enable VIRTIO_MENU --enable VIRTIO_PCI --enable VIRTIO_FS \
	--enable VIRTIO_NET --enable HW_RANDOM_VIRTIO --enable RTC_DRV_PL031 --enable SERIAL_AMBA_PL011 --enable SERIAL_AMBA_PL011_CONSOLE \
	--enable USBIP_CORE --enable USBIP_VUDC --enable ARM_PSCI_FW --enable GPIO_PL061 --enable POWER_RESET_GPIO
$make olddefconfig
for want in PCI_HOST_GENERIC SCSI_UFSHCD_PCI DRM_BOCHS USB_DUMMY_HCD USBIP_VUDC VIRTIO_NET TEST_POWER VIRTIO_FS SERIAL_AMBA_PL011_CONSOLE USB_CONFIGFS_F_FS FB_DEVICE; do
	grep -q "^CONFIG_$want=y" "$w/build/.config" || { echo "not built in: $want" >&2; exit 1; }
done
$make -j"${JOBS:-16}" Image
cp "$w/build/arch/arm64/boot/Image" "$w/build/.config" "$out/"
git -C "$w/src" rev-parse HEAD > "$out/COMMIT"
