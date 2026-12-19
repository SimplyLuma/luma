# SPDX-License-Identifier: GPL-2.0-only
# Device RPM around upstream Linux's kernel/module install targets.
%global debug_package %{nil}
%global _missing_build_ids_terminate_build 0
%global __provides_exclude_from ^/usr/lib/modules/.*$
%global __requires_exclude_from ^/usr/lib/modules/.*$
# modules_install strips before signing; RPM must not strip again.
%global __spec_install_post %{nil}
%global kver 7.3.6-15.luma.zenbooka16.fc44.aarch64
%global dtb qcom/glymur-asus-zenbook-a16-ux3607oa.dtb
Name: kernel-zenbook-a16
Version: 7.3.6
Release: 15.luma.zenbooka16%{?dist}
Summary: Linux for the ASUS Zenbook A16 (UX3607OA, Snapdragon X2 Elite)
License: GPL-2.0-only
URL: https://www.kernel.org
ExclusiveArch: aarch64
Source0: luma-zenbook-a16-sources.tar.gz
Source1: linux-7.3.6.tar.xz
Source2: zenbook-a16-linux-5b87775.tar.gz
BuildRequires: bash bc binutils bison dwarves elfutils-libelf-devel flex gcc git
BuildRequires: make openssl-devel perl python3 rsync rpm-build kmod file systemd-rpm-macros
Requires: kmod
Provides: kernel = %{version}-%{release}
Provides: kernel-core = %{version}-%{release}
Provides: kernel-modules = %{version}-%{release}
Provides: kernel-modules-core = %{version}-%{release}
Provides: kernel-modules-extra = %{version}-%{release}
Provides: kernel-uname-r = %{kver}
Provides: kernel-core-uname-r = %{kver}
Provides: kernel-modules-uname-r = %{kver}
Provides: kernel-modules-core-uname-r = %{kver}
Provides: kernel-modules-extra-uname-r = %{kver}
Provides: kmod(squashfs.ko)

%description
Linux 7.3.6 with the FixItFoundry ASUS Zenbook A16 stable series (Qualcomm
Glymur laptop backports and A16 board fixes), modules, the A16 device tree
and the source lock. Selected only by the experimental UX3607OA device
profile; not a Fedora kernel replacement elsewhere.

%prep
%setup -q -n luma-zenbook-a16-sources
%if ! 0%{?_luma_prepared_source:1}
bash scripts/kernel/prepare-zenbook-a16.sh %{SOURCE1} %{SOURCE2} prepared
%endif

%build
export ARCH=arm64 CROSS_COMPILE="%{?_luma_cross_compile}"
export KBUILD_BUILD_USER=luma KBUILD_BUILD_HOST=builder KBUILD_BUILD_VERSION=1
export KBUILD_BUILD_TIMESTAMP='2026-12-05 00:00:00 UTC'
source_dir="%{?_luma_prepared_source}%{!?_luma_prepared_source:$PWD/prepared/linux-7.3.6}"
output_dir="%{?_luma_prepared_output}%{!?_luma_prepared_output:$PWD/kernel-build}"
%if ! 0%{?_luma_prepared_output:1}
bash scripts/kernel/configure-zenbook-a16.sh "$source_dir" "$output_dir" "$PWD/prepared/a16"
make -C "$source_dir" O="$output_dir" %{?_smp_mflags} Image modules %{dtb}
%endif
test "$(make -s -C "$source_dir" O="$output_dir" kernelrelease)" = %{kver}

%install
export ARCH=arm64 CROSS_COMPILE="%{?_luma_cross_compile}"
source_dir="%{?_luma_prepared_source}%{!?_luma_prepared_source:$PWD/prepared/linux-7.3.6}"
output_dir="%{?_luma_prepared_output}%{!?_luma_prepared_output:$PWD/kernel-build}"
make -C "$source_dir" O="$output_dir" %{?_smp_mflags} \
    INSTALL_MOD_PATH=%{buildroot}/usr INSTALL_MOD_STRIP=1 DEPMOD=true modules_install
install -m 0644 "$output_dir/arch/arm64/boot/Image" %{buildroot}/usr/lib/modules/%{kver}/vmlinuz
install -m 0644 "$output_dir/.config" %{buildroot}/usr/lib/modules/%{kver}/config
install -m 0644 "$output_dir/System.map" %{buildroot}/usr/lib/modules/%{kver}/System.map
install -D -m 0644 "$output_dir/arch/arm64/boot/dts/%{dtb}" %{buildroot}/usr/lib/modules/%{kver}/dtb/%{dtb}
# A single devicetree file makes libostree write a devicetree line into
# every boot entry of a deployment.
install -m 0644 "$output_dir/arch/arm64/boot/dts/%{dtb}" %{buildroot}/usr/lib/modules/%{kver}/devicetree
rm -f %{buildroot}/usr/lib/modules/%{kver}/build %{buildroot}/usr/lib/modules/%{kver}/source
install -D -m 0644 config/kernel/zenbook-a16-7.3.json %{buildroot}/usr/share/luma/kernel/source-lock.json
# The PMIC RTC counter's epoch offset (see the helper's header).
install -D -m 0755 devices/asus/ux3607oa/rtc/luma-ux3607oa-rtc %{buildroot}/usr/libexec/luma/luma-ux3607oa-rtc
install -d -m 0755 %{buildroot}%{_unitdir}/sysinit.target.wants %{buildroot}%{_unitdir}/timers.target.wants
install -m 0644 devices/asus/ux3607oa/rtc/luma-ux3607oa-rtc-restore.service \
    devices/asus/ux3607oa/rtc/luma-ux3607oa-rtc-save.service \
    devices/asus/ux3607oa/rtc/luma-ux3607oa-rtc-save.timer %{buildroot}%{_unitdir}/
ln -s ../luma-ux3607oa-rtc-restore.service %{buildroot}%{_unitdir}/sysinit.target.wants/
ln -s ../luma-ux3607oa-rtc-save.timer %{buildroot}%{_unitdir}/timers.target.wants/
# USB4 host router images, extracted on the machine from ASUS's USB4 driver
# (QcUsb4Filter8480.sys) in the device firmware store; see the helper.
install -D -m 0755 devices/asus/ux3607oa/usb4/luma-ux3607oa-usb4-firmware %{buildroot}/usr/libexec/luma/luma-ux3607oa-usb4-firmware
install -d -m 0755 %{buildroot}%{_unitdir}/paths.target.wants
install -m 0644 devices/asus/ux3607oa/usb4/luma-ux3607oa-usb4-firmware.service \
    devices/asus/ux3607oa/usb4/luma-ux3607oa-usb4-firmware.path %{buildroot}%{_unitdir}/
ln -s ../luma-ux3607oa-usb4-firmware.service %{buildroot}%{_unitdir}/sysinit.target.wants/
ln -s ../luma-ux3607oa-usb4-firmware.path %{buildroot}%{_unitdir}/paths.target.wants/
install -D -m 0644 devices/asus/ux3607oa/usb4/luma-ux3607oa-usb4.conf %{buildroot}/usr/lib/modprobe.d/luma-ux3607oa-usb4.conf
install -d -m 0755 %{buildroot}/usr/share/licenses/%{name}
install -m 0644 "$source_dir/COPYING" "$source_dir/LICENSES/preferred/GPL-2.0" \
    "$source_dir/LICENSES/exceptions/Linux-syscall-note" %{buildroot}/usr/share/licenses/%{name}/

%check
grep -Fxq 'CONFIG_SQUASHFS=y' %{buildroot}/usr/lib/modules/%{kver}/config
grep -Fxq 'CONFIG_SECURITY_SELINUX=y' %{buildroot}/usr/lib/modules/%{kver}/config
grep -Fxq 'CONFIG_ANDROID_BINDERFS=y' %{buildroot}/usr/lib/modules/%{kver}/config
grep -Fxq '# CONFIG_RTC_DRV_QCOM_GLINK is not set' %{buildroot}/usr/lib/modules/%{kver}/config
bash -n %{buildroot}/usr/libexec/luma/luma-ux3607oa-rtc
python3 -I -m py_compile %{buildroot}/usr/libexec/luma/luma-ux3607oa-usb4-firmware
rm -rf %{buildroot}/usr/libexec/luma/__pycache__
grep -Fxq 'CONFIG_USB4_QCOM=m' %{buildroot}/usr/lib/modules/%{kver}/config
grep -Fxq 'CONFIG_PCIE_QCOM_USB4=y' %{buildroot}/usr/lib/modules/%{kver}/config
test "$(dtc -I dtb -O dts %{buildroot}/usr/lib/modules/%{kver}/devicetree 2>/dev/null | grep -c '"qcom,glymur-usb4"')" = 2
grep -Fxq 'kernel/fs/squashfs/squashfs.ko' %{buildroot}/usr/lib/modules/%{kver}/modules.builtin
file %{buildroot}/usr/lib/modules/%{kver}/vmlinuz | grep -E 'ARM64|Aarch64|aarch64'
cmp %{buildroot}/usr/lib/modules/%{kver}/devicetree %{buildroot}/usr/lib/modules/%{kver}/dtb/%{dtb}
dtc -I dtb -O dts %{buildroot}/usr/lib/modules/%{kver}/devicetree 2>/dev/null | grep -Fq '"asus,zenbook-a16-ux3607oa"'
python3 - '%{buildroot}/usr/lib/modules/%{kver}' <<'PY'
import pathlib,subprocess,sys
root=pathlib.Path(sys.argv[1])
modules=sorted(p for p in root.rglob('*') if p.is_file() and '.ko' in p.name)
if not modules: raise SystemExit('No kernel modules packaged')
for p in modules:
    if not subprocess.check_output(['modinfo','-F','signer',str(p)],text=True).strip():
        raise SystemExit('Unsigned installed module: '+str(p))
print('Verified module signatures:',len(modules))
PY

%post
/usr/sbin/depmod %{kver} || exit $?

%files
%defattr(0644,root,root,0755)
%license /usr/share/licenses/%{name}
/usr/lib/modules/%{kver}
/usr/share/luma/kernel/source-lock.json
%attr(0755,root,root) /usr/libexec/luma/luma-ux3607oa-rtc
%{_unitdir}/luma-ux3607oa-rtc-restore.service
%{_unitdir}/luma-ux3607oa-rtc-save.service
%{_unitdir}/luma-ux3607oa-rtc-save.timer
%{_unitdir}/sysinit.target.wants/luma-ux3607oa-rtc-restore.service
%{_unitdir}/timers.target.wants/luma-ux3607oa-rtc-save.timer
%attr(0755,root,root) /usr/libexec/luma/luma-ux3607oa-usb4-firmware
%{_unitdir}/luma-ux3607oa-usb4-firmware.service
%{_unitdir}/luma-ux3607oa-usb4-firmware.path
%{_unitdir}/sysinit.target.wants/luma-ux3607oa-usb4-firmware.service
%{_unitdir}/paths.target.wants/luma-ux3607oa-usb4-firmware.path
/usr/lib/modprobe.d/luma-ux3607oa-usb4.conf

%changelog
* Fri Dec 18 2026 Project Luma <builder@simplyluma.com> - 7.3.6-15.luma.zenbooka16
- DisplayPort: the sink's link caps stay valid while an HPD pulse has them read again, and a failed read keeps the last ones, so modesets no longer fail with EINVAL meanwhile (patch 0055)

* Fri Dec 18 2026 Project Luma <builder@simplyluma.com> - 7.3.6-14.luma.zenbooka16
- DisplayPort: an external output whose link does not train is reported disconnected and offered again after 2, 5 and 15 s (patch 0052)
- DisplayPort: commits no longer wait for flushes and vblanks of an output without a stream (patch 0053)
- DisplayPort: KUnit tests for failed link training, off in this build (patch 0054)

* Tue Dec 15 2026 Project Luma <builder@simplyluma.com> - 7.3.6-13.luma.zenbooka16
- Type-C: alternate mode drivers no longer put the port in safe state 0.8 s after a Thunderbolt dock connects (patch 0050)
- USB4: after a disconnect the driver releases DP IN itself when the router no longer answers, so the router can restart (patch 0051)

* Mon Dec 14 2026 Project Luma <builder@simplyluma.com> - 7.3.6-12.luma.zenbooka16
- PCIe: a Root Port with a WAKE# line no longer keeps the Wi-Fi chip powered while its link is down in suspend; replaces patches 0035-0036 of 7.3.6-8

* Fri Dec 11 2026 Project Luma <builder@simplyluma.com> - 7.3.6-10.luma.zenbooka16
- qcom_battmgr: the USB supply has one online state, ending a uevent and glink interrupt storm while charging (patch 0039)
- schedutil is the default cpufreq governor, so energy-aware scheduling runs

* Thu Dec 10 2026 Project Luma <builder@simplyluma.com> - 7.3.6-9.luma.zenbooka16
- Speaker protection VI feedback capture opens with 8 channels (patch 0037)
- Device tree sets chassis-type to laptop (patch 0038)

* Wed Dec 09 2026 Project Luma <builder@simplyluma.com> - 7.3.6-8.luma.zenbooka16
- QCC2072 Wi-Fi stays powered across system suspend (patches 0035-0036):
  the PCIe host no longer cuts power to endpoints with D3cold disabled,
  and ath12k disables D3cold for QCC2072

* Wed Dec 09 2026 Project Luma <builder@simplyluma.com> - 7.3.6-7.luma.zenbooka16
- USB4/Thunderbolt host routers (patches 0022-): Glymur USB4 host router,
  tunnelled PCIe, DP tunnels and Type-C handover from the Omarchy kernel, both
  A16 routers in the devicetree; router firmware loaded on first use
- Router images extracted on the machine from ASUS's QcUsb4Filter8480.sys in
  the device firmware store (luma-ux3607oa-usb4-firmware)
- pmic_glink_altmode resyncs port state after resume; msm DP retries link
  training with LTTPRs in transparent mode
- WSA VI backend takes 2 to 8 channels
- Suspend-to-idle stops the USB4 host router and reconnects the partner
  after resume (keeping it across sleep hung the machine with a dock)
- No CL low-power link states on USB4/Thunderbolt links (thunderbolt clx=0)
- The USB-C "dock won't work" notice is gone: Thunderbolt docks work
- DP through Thunderbolt docks: rate and lanes in router AUX replies are kept
  within the tunnel's common link caps (patch 0031)
- DP IN release no longer waits for DRM; it completes when msm stops the
  stream's link and the CM retries the DP tunnel (patches 0032-0033)
- thunderbolt_qcom.preset_mask selects the router TxFFE preset mask
  (0 keeps 0x4421) (patch 0034)

* Tue Dec 08 2026 Project Luma <builder@simplyluma.com> - 7.3.6-6.luma.zenbooka16
- AudioReach speaker protection support (patches 0007-0021): module parameter
  blobs, per-board calibration file (qcom/glymur/<board>-cal.bin, fail closed),
  module control links, SP VI for up to four speakers, R0T0/mode/calibration
  result controls with safe R0/T0 by default, S32_LE capture, WSA884x VI sense
  capture DAI, WSA VI feedback backend and A16 VI link
- Speakers only play with protection on boards flagged
  qcom,speaker-protection-required (the A16): playback needs a calibrated SP
  graph with VI feedback that starts within 500 ms and keeps running
- KUnit tests for the AudioReach helpers (modules, not run at boot)
