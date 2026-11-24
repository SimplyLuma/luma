# SPDX-License-Identifier: Apache-2.0
# Kernel modules of the Retroid Pocket 6 kernel (SimplyLuma/linux tag
# luma-kernel-7.2.15-luma-sm8550.1: luma-7.2 with the sm8550 family branch,
# arch/arm64/configs/defconfig with luma/config/sm8550.fragment, built by
# scripts/kernel/build-device-kernel.sh), the build whose Image the Retroid
# Pocket 6 boot image carries. Source0 is that build's /usr/lib/modules/<release>
# plus the boot image and its luma-device-boot declaration in
# /usr/lib/luma/device-boot/retroidpocket-rp6/
# (scripts/devices/build-device-kernel-package.sh). The modules are signed with
# that build's key, so the package and the boot image change together. The
# directory holds no vmlinuz, so rpm-ostree keeps the base image's kernel as
# the deployment's; the device boots its own kernel from the boot partition.
%global kver 7.2.15-luma-sm8550.1
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none

Name:           kernel-modules-luma-rp6
Version:        7.2.15
Release:        1.luma.sm8550.1%{?dist}
Summary:        Kernel modules for the Retroid Pocket 6 kernel
License:        GPL-2.0-only
URL:            https://github.com/SimplyLuma/linux/tree/luma-kernel-7.2.15-luma-sm8550.1
Source0:        rp6-kernel-modules.tar
ExclusiveArch:  aarch64
AutoReqProv:    no
BuildRequires:  python3
# The slot tool the boot image declaration names.
Requires:       qbootctl

%description
Loadable modules (and their modules.* indexes) for the Retroid Pocket 6
kernel %{kver}, which boots from the device's boot partition, and that
kernel's boot image for luma-device-boot. Installed from the Retroid Pocket 6
device repository.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f usr/lib/modules/%{kver}/modules.dep

%build

%install
install -d %{buildroot}/usr/lib/modules %{buildroot}%{_prefix}/lib/luma/device-boot
cp -a usr/lib/modules/%{kver} %{buildroot}/usr/lib/modules/
cp -a usr/lib/luma/device-boot/retroidpocket-rp6 %{buildroot}%{_prefix}/lib/luma/device-boot/
# Ship 0755/0644 whatever the build host's setgid bits and ACL masks were.
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod u+rw,go-w,go+rX {} +

%check
test -z "$(find %{buildroot} -type d ! -perm 0755)"
test -z "$(find %{buildroot} -type f ! -perm -0444)"
# The boot image and its declaration agree, and it writes only boot_a/boot_b.
d=%{buildroot}%{_prefix}/lib/luma/device-boot/retroidpocket-rp6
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
# The drivers that load firmware at probe are modules (luma/config/sm8550.fragment).
for k in remoteproc/qcom_q6v5_pas net/wireless/ath/ath12k/ath12k input/joystick/rsinput \
    input/touchscreen/edt-ft5x06 hwmon/pwm-fan; do
  ls $m/kernel/drivers/$k.ko* >/dev/null
done
# Root-path drivers are built in: the ramdisk carries no modules.
for k in drivers/ufs/host/ufs-qcom drivers/phy/qualcomm/phy-qcom-qmp-ufs drivers/gpu/drm/msm/msm \
    drivers/gpu/drm/panel/panel-visionox-vtdr6130 drivers/clk/qcom/gcc-sm8550; do
  grep -qx "kernel/$k.ko" $m/modules.builtin
done
test "$(find $m/kernel -name '*.ko*' | wc -l)" -gt 300

%files
%dir /usr/lib/modules/%{kver}
/usr/lib/modules/%{kver}/kernel/
/usr/lib/modules/%{kver}/modules.*
%dir %{_prefix}/lib/luma
%dir %{_prefix}/lib/luma/device-boot
%{_prefix}/lib/luma/device-boot/retroidpocket-rp6/

%changelog
* Sun Nov 22 2026 Project Luma <maintainers@projectluma.org> - 7.2.15-1.luma.sm8550.1
- Modules and boot image of the first Retroid Pocket 6 kernel, for the shared
  ARM image.
