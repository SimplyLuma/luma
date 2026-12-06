# SPDX-License-Identifier: Apache-2.0
# Kernel modules of the Realme 6 Pro (reatoll) kernel (SimplyLuma/linux
# branch sm7125, configuration luma/config/sm7125.fragment over the shared
# luma.fragment and release.fragment). Source0 is the modules_install tree
# without vmlinuz and the boot images. The modules are zstd-compressed
# (CONFIG_MODULE_COMPRESS_ZSTD) and the package holds no vmlinuz, so
# rpm-ostree keeps the base image kernel as the deployment kernel; the
# phone boots its own kernel from the boot partition and loads these.
# Touch (nt36xxx), its SPI controller (spi-geni-qcom) and the input event
# interface (evdev) are built in, so the first boot works before this
# package layers. The USB serial console
# (g_serial) is a module: release boot images carry no console, and the
# debug boot image variant loads it from the initramfs.
%global kver 7.2.15-luma1-reatoll+
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none

Name:           kernel-modules-luma-reatoll
Version:        7.2.15
Release:        1.luma.reatoll1.6%{?dist}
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
# First-boot built-ins: touch and its SPI controller
grep -qx kernel/drivers/input/touchscreen/nt36xxx_spi_ts.ko $m/modules.builtin
grep -qx kernel/drivers/spi/spi-geni-qcom.ko $m/modules.builtin
# The input event interface is built in: without it the first boot has
# no /dev/input and both the power key and touch are invisible
grep -qx kernel/drivers/input/evdev.ko $m/modules.builtin
# The USB serial console is a module: release images carry no console
test -f $m/kernel/drivers/usb/gadget/legacy/g_serial.ko.zst
! grep -qx kernel/drivers/usb/gadget/legacy/g_serial.ko $m/modules.builtin
# The panel backlight is built in: the panel driver must not defer
grep -qx kernel/drivers/video/backlight/qcom-wled.ko $m/modules.builtin
# The Oplus sensor devinfo is a module, loaded before the ADSP remoteproc
test -f $m/kernel/drivers/soc/qcom/oplus-sensor-devinfo.ko.zst
! grep -qx kernel/drivers/soc/qcom/oplus-sensor-devinfo.ko $m/modules.builtin

%files
%dir /usr/lib/modules/%{kver}
/usr/lib/modules/%{kver}/kernel/
/usr/lib/modules/%{kver}/modules.*

%changelog
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.6
- snd-q6dsp-common carries the upstream clk_q6dsp_prepare fix
  (bd6e011c8121, backport 4feda81f604e on branch sm7125): set driver
  data before registering clocks, so an ADSP SSR with orphaned clocks
  no longer oopses. Shipped as a surgery build: the module tree comes
  from the installed reatoll1.4 package and only snd-q6dsp-common is
  replaced; the next full kernel build must regenerate the Source0 tar
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.4
- evdev is built in: without it the first boot has no /dev/input and
  the power key and touch are invisible to userspace
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.3
- WLED backlight built in (the built-in panel must not defer), the
  Oplus sensor devinfo module for the ADSP sensor firmware
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.2
- g_serial is a module again: release boot images carry no console; the
  debug boot image variant loads it from the initramfs
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.1
- Modules of the reatoll port kernel 7.2.15-luma1-reatoll+ (Luma 7.2 base,
  the ported SM7125 patch series and the reatoll device drivers), zstd
  compressed, with touch, spi-geni-qcom and g_serial built in
