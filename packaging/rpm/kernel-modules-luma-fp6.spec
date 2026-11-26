# SPDX-License-Identifier: Apache-2.0
# Kernel modules of the Fairphone 6 kernel (SimplyLuma/linux tag
# luma-kernel-7.2.15-luma1: luma-7.2 with the milos family branch, the arm64
# defconfig with luma/config/milos.fragment, built by
# scripts/kernel/build-fp6.sh), the build whose Image the Fairphone 6 boot
# image carries. Source0 is that build's
# /usr/lib/modules/<release> without vmlinuz and the boot images
# (scripts/packages/build-kernel-modules-luma-fp6.sh). The modules are signed
# with that build's key and match its BTF, so the package and the boot image
# change together. The directory holds no
# vmlinuz, so rpm-ostree keeps the base image's kernel as the deployment's;
# the Fairphone 6 boots its own kernel from the boot partition and loads these.
# The package also carries that kernel's Android GPU admission entry
# (scripts/kernel/fp6-android-gpu-admission.py), so luma-android-runtime admits
# exactly the kernel this package belongs to, and only when device.toml
# [kernel.android_gpu] qualified its GPU inputs.
# It carries that kernel's boot image too, with its declaration for
# luma-device-boot (luma-update) in /usr/lib/luma/device-boot/fairphone-fp6/:
# a deployment that brings these modules writes the image to the inactive boot
# slot and restarts into it once (device.toml [boot_update]).
%global kver 7.2.15-luma1
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none

Name:           kernel-modules-luma-fp6
Version:        7.2.15
Release:        1.luma1%{?dist}
Summary:        Kernel modules for the Fairphone 6 kernel
License:        GPL-2.0-only
URL:            https://gitlab.com/simplyluma/linux/-/tree/luma-kernel-7.2.15-luma1
Source0:        fp6-kernel-modules.tar
ExclusiveArch:  aarch64
AutoReqProv:    no
BuildRequires:  python3
# The slot tool the boot image declaration names.
Requires:       qbootctl

%description
Loadable modules (and their modules.* indexes) for the Fairphone 6 kernel
%{kver}, which boots from the phone's boot partition. Installed from the
Fairphone 6 device repository.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f usr/lib/modules/%{kver}/modules.dep

%build

%install
install -d %{buildroot}/usr/lib/modules
cp -a usr/lib/modules/%{kver} %{buildroot}/usr/lib/modules/
install -D -m 0644 usr/share/luma/android/hardware/fairphone-fp6-kernel-notes.d/%{kver}.sha256 \
  %{buildroot}%{_datadir}/luma/android/hardware/fairphone-fp6-kernel-notes.d/%{kver}.sha256

install -d %{buildroot}%{_prefix}/lib/luma/device-boot
cp -a usr/lib/luma/device-boot/fairphone-fp6 %{buildroot}%{_prefix}/lib/luma/device-boot/
# cp -a and install -d keep the build host's setgid bits and ACL masks; ship 0755/0644
# (00755: GNU chmod keeps a directory's setgid bit for 0755).
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod u+rw,go-w,go+rX {} +

%check
# Users read the modules and the admission directory (luma-android runs unprivileged).
test -z "$(find %{buildroot} -type d ! -perm 0755)"
test -z "$(find %{buildroot} -type f ! -perm -0444)"
# The boot image and its declaration agree, and it writes only boot_a/boot_b.
d=%{buildroot}%{_prefix}/lib/luma/device-boot/fairphone-fp6
python3 - $d <<'PY'
import hashlib, json, sys
d = sys.argv[1]
m = json.load(open(f"{d}/device-boot.json"))
assert m["schema"] == 1 and m["slots"] == "qbootctl" and m["kernel_release"] == "%{kver}", m
assert sorted(m["partitions"]) == ["boot_a", "boot_b"], m["partitions"]
(image,) = m["images"]
data = open(f"{d}/{image['file']}", "rb").read()
assert image["partition"] == "boot" and data[:8] == b"ANDROID!"
assert len(data) == image["size"] <= image["partition_size"] and hashlib.sha256(data).hexdigest() == image["sha256"]
PY
m=%{buildroot}/usr/lib/modules/%{kver}
test ! -e $m/vmlinuz && test ! -e $m/initramfs.img && test ! -e $m/aboot.img
test -f $m/kernel/fs/erofs/erofs.ko.zst && test -f $m/kernel/fs/overlayfs/overlay.ko.zst
test "$(find $m/kernel -name '*.ko.zst' | wc -l)" -gt 300
# One admission file; any entry in it is a bare sha256 (the runtime refuses a malformed file).
a=%{buildroot}%{_datadir}/luma/android/hardware/fairphone-fp6-kernel-notes.d/%{kver}.sha256
test -f $a && ! grep -Ev '^(#.*|[0-9a-f]{64}  %{kver})?$' $a
# FUSE is built in (luma/config/milos.fragment).
test ! -e $m/kernel/fs/fuse/fuse.ko.zst && grep -qx kernel/fs/fuse/fuse.ko $m/modules.builtin
# Motion and environment sensors (milos branch).
for k in i2c/busses/i2c-gpio spi/spi-gpio iio/imu/inv_icm42600/inv-icm42600-spi \
    iio/light/stk3310 iio/magnetometer/qmc6308 iio/pressure/dps310; do
  test -f $m/kernel/drivers/$k.ko.zst
done
# firewalld's nftables fib match and conntrack helpers (config/kernel/fp6.fragment).
for k in nft_fib_inet nf_conntrack_amanda nf_conntrack_ftp nf_conntrack_h323 \
    nf_conntrack_irc nf_conntrack_netbios_ns nf_conntrack_pptp nf_conntrack_sane \
    nf_conntrack_sip nf_conntrack_snmp nf_conntrack_tftp; do
  test -f $m/kernel/net/netfilter/$k.ko.zst
done

%files
%dir /usr/lib/modules/%{kver}
/usr/lib/modules/%{kver}/kernel/
/usr/lib/modules/%{kver}/modules.*
%dir %{_datadir}/luma/android/hardware/fairphone-fp6-kernel-notes.d
%{_datadir}/luma/android/hardware/fairphone-fp6-kernel-notes.d/%{kver}.sha256
%dir %{_prefix}/lib/luma
%dir %{_prefix}/lib/luma/device-boot
%{_prefix}/lib/luma/device-boot/fairphone-fp6/

%changelog
* Thu Nov 26 2026 Project Luma <maintainers@projectluma.org> - 7.2.15-1.luma1
- Kernel luma-kernel-7.2.15-luma1, the first Luma kernel release: Linux
  7.2.15 (luma-7.2) with every family branch merged, arm64 defconfig with
  the luma, family and release fragments. Carries everything selinux1.10
  had (0002, 0004, 0039 to 0043, the firewalld netfilter modules) as commits.

* Sun Nov 22 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.10
- 0043: derive power_now from voltage times current on the SM8550 variant
  too; milos matches qcom,sm8550-pmic-glink, so selinux1.9 reported 0

* Sun Nov 22 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.9
- Build the kernel with patches 0041 (UFS powered down in system suspend),
  0042 (touch controller reset before its interrupt is unmasked) and 0043
  (battery power_now from voltage times current) and carry its boot image

* Wed Nov 18 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.8
- Ship directories 0755 and files world-readable. selinux1.7 kept the build
  host's 2750/0770 modes, so luma-android could not read the GPU admission
  directory and Android fell back to software rendering.

* Wed Nov 18 2026 Malak Sedarous <18029995+malaksedarous@users.noreply.github.com> - 7.1.2-1.luma.ims1.gmu2.selinux1.7
- Rebuilt with NFT_FIB_INET and the ten conntrack helpers firewalld ships
  (config/kernel/fp6.fragment), so firewalld loads its ruleset.

* Sat Nov 14 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.6
- Carry the boot image of this kernel build and its luma-device-boot
  declaration in /usr/lib/luma/device-boot/fairphone-fp6/, so installed phones
  get the kernel these modules belong to (written to the inactive boot slot,
  one restart, bootloader fallback). Requires qbootctl.
- The kernel with 0002, 0004 and 0039-0042 (notes bd0064a7) passed the
  Android GPU qualification: the admission entry now admits it.

* Fri Nov 13 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.5
- Rebuilt with the A810 GMU patches 0002 (timeout diagnostics) and 0004
  (Gen8.3 650 MHz GMU boot rate) over 0039-0042: the Android GPU candidate
  kernel. Not qualified yet, so the admission entry admits nothing. Matches
  the boot image built from the same kernel.

* Fri Nov 13 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.4
- Ship the kernel's Android GPU admission entry, written by the kernel build
  from devices/fairphone/fp6/device.toml [kernel.android_gpu]. This kernel
  lacks the A810 GMU patches 0002/0004, so the entry admits nothing.

* Fri Nov 13 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.3
- Rebuilt with kernel patches 0039-0042: ICM-42630, STK36C61, QMC6308 and
  SPL07-003 sensor drivers on bit-banged I2C/SPI, UFS power-down during
  system suspend, touch controller reset before unmasking its interrupt.
  Matches the boot image built from the same kernel.

* Mon Nov 09 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.2
- Rebuilt with config/kernel/fp6.fragment: FUSE is built in, so rofiles-fuse
  works before this package is layered. Matches the boot image built from the
  same kernel.

* Wed Nov 04 2026 Project Luma <maintainers@projectluma.org> - 7.1.2-1.luma.ims1.gmu2.selinux1.1
- Modules of the Fairphone 6 Alpha 1 kernel (Luma 1.0.0-nightly.20261015.25),
  for the shared ARM image.
