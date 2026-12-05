# SPDX-License-Identifier: Apache-2.0
# Kernel modules of the Realme 6 Pro (reatoll) kernel (SimplyLuma/linux
# branch sm7125, configuration luma/config/sm7125.fragment over the shared
# luma.fragment and release.fragment). Source0 is the modules_install tree
# without vmlinuz and the boot images. The modules are zstd-compressed
# (CONFIG_MODULE_COMPRESS_ZSTD) and the package holds no vmlinuz, so
# rpm-ostree keeps the base image kernel as the deployment kernel; the
# phone boots its own kernel from the boot partition and loads these.
# Touch (nt36xxx), its SPI controller (spi-geni-qcom) and the USB serial
# console (g_serial) are built in, so the first boot works before this
# package layers.
%global kver 7.2.15-luma1-reatoll+
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none

Name:           kernel-modules-luma-reatoll
Version:        7.2.15
Release:        1.luma.reatoll1.1%{?dist}
Summary:        Kernel modules for the Realme 6 Pro kernel
License:        GPL-2.0-only
URL:            https://gitlab.com/arielrossolato/linux/-/tree/sm7125
Source0:        reatoll-kernel-modules.tar
ExclusiveArch:  aarch64
AutoReqProv:    no

%description
Loadable modules (and their modules.* indexes) for the Realme 6 Pro kernel
%{kver}, which boots from the phone boot partition. Installed from the
Realme 6 Pro device repository.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f usr/lib/modules/%{kver}/modules.dep

%build

%install
install -d %{buildroot}/usr/lib/modules
cp -a usr/lib/modules/%{kver} %{buildroot}/usr/lib/modules/
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod u+rw,go-w,go+rX {} +

%check
m=%{buildroot}/usr/lib/modules/%{kver}
test ! -e $m/vmlinuz && test ! -e $m/initramfs.img && test ! -e $m/aboot.img
test -f $m/kernel/fs/erofs/erofs.ko.zst && test -f $m/kernel/fs/overlayfs/overlay.ko.zst
test "$(find $m/kernel -name '*.ko.zst' | wc -l)" -gt 300
# First-boot built-ins: touch, its SPI controller, the USB serial console
grep -qx kernel/drivers/input/touchscreen/nt36xxx_spi_ts.ko $m/modules.builtin
grep -qx kernel/drivers/spi/spi-geni-qcom.ko $m/modules.builtin
grep -qx kernel/drivers/usb/gadget/legacy/g_serial.ko $m/modules.builtin

%files
%dir /usr/lib/modules/%{kver}
/usr/lib/modules/%{kver}/kernel/
/usr/lib/modules/%{kver}/modules.*

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.1
- Modules of the reatoll port kernel 7.2.15-luma1-reatoll+ (Luma 7.2 base,
  the ported SM7125 patch series and the reatoll device drivers), zstd
  compressed, with touch, spi-geni-qcom and g_serial built in
