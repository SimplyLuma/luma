# SPDX-License-Identifier: GPL-2.0-only
# Kernel modules of the Realme 6 Pro (reatoll) kernel, release reatoll1.20.
# The source head is arielrossolato/linux:sm7125 at
# 925382a3f081ebb04c33f85c766df577346c8b6f, proposed in SimplyLuma/linux
# PR #12 against base luma-7.2. The source recipe is
# scripts/packages/build-kernel-modules-luma-reatoll.sh; it requires that
# exact head, a clean source tree, and SHA-256-pinned
# luma/config/luma.fragment, sm7125.fragment and release.fragment. It resolves
# a fresh config with O= but does not compare it with the deployed config.
# Source0 is generated from the verified deployed 1.20 modules_install tree
# and is never committed. This is not a fresh kernel or module build. A future
# fresh build comparing with the
# archived modules must use /ksrc with clang/LLD 22.1.8 because DWARF
# DW_AT_comp_dir makes hashes sensitive to the build path; cross-host binary
# reproducibility is not claimed. The phone boots its kernel from the boot
# partition; this RPM carries no vmlinuz, initramfs or boot image. Touch,
# SPI, evdev and WLED are built in; g_serial and the fingerprint/fastrpc/
# audio helpers are modules.
%global kver 7.2.15-luma1-reatoll+
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none

Name:           kernel-modules-luma-reatoll
Version:        7.2.15
Release:        1.luma.reatoll1.20%{?dist}
Summary:        Kernel modules for the Realme 6 Pro kernel
License:        GPL-2.0-only
URL:            https://github.com/SimplyLuma/linux/pull/12
Source0:        reatoll-kernel-modules.tar
Source1:        kernel-modules-luma-reatoll-1.20.modules.sha256
ExclusiveArch:  aarch64
AutoReqProv:    no

%description
Loadable modules (and their modules.* indexes) for the Realme 6 Pro kernel
%{kver}, which boots from the phone boot partition. The reatoll1.20
payload has 806 zstd-compressed modules in the supplied deployed tree.
The recipe separately resolves the published config fragments at the
pinned head; this is not a kernel recompile and does not establish
deployed-config equivalence. Source1 pins every module, including
fastrpc, goodix_fp_tee, tfa9874, q6asm and q6voice-common; %check rejects
any missing, extra or changed module. The RPM header is not claimed to be
byte-identical to the archived phone RPM.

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
test "$(find $m/kernel -name '*.ko.zst' | wc -l)" -eq 806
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
# Fingerprint stack: the goodix_fp_tee helper module ships, and the
# qseecom firmware layer + TEE driver are built into the kernel
test -f $m/kernel/drivers/misc/goodix_fp_tee.ko.zst
grep -qx kernel/drivers/tee/qseecom/qseecomtee.ko $m/modules.builtin
grep -qx kernel/drivers/firmware/qcom/qcom_qseecom.ko $m/modules.builtin
# Phone-verified audio set from the cumulative tree
test -f $m/kernel/sound/soc/qcom/qdsp6/q6voice.ko.zst
# Complete deployed payload: every compressed module is pinned.
(cd "$m" && sha256sum --check --strict --quiet %{SOURCE1})

%files
%dir /usr/lib/modules/%{kver}
/usr/lib/modules/%{kver}/kernel/
/usr/lib/modules/%{kver}/modules.*

%changelog
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.20
- Pin linux head 925382a3f081 and the three published config fragments.
  Resolve a fresh O= config without claiming deployed-config equivalence.
  Verify the supplied deployed 1.20 payload's complete 806-module SHA-256
  manifest before and after rpmbuild; this is not a fresh kernel build and
  the hardware gate remains open. Add the fastrpc pin and update the
  fingerprint/audio pins to the verified 1.20 payload. Archived phone RPM
  MD5 was cc6888ca83a40135d24db7c338a41770; a new RPM header and
  cross-host binary identity are not claimed. No modules or archives are
  committed.
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.12
- full-tree rebuild of the sm7125 branch with the samcday qseecom-tee
  series: qseecom firmware layer + TEE driver built in, goodix_fp_tee
  fingerprint helper module added (GF3626 via the stock Goodix QSEE
  trustlet), cumulative audio set carried in-tree; supersedes the
  1.6-1.11 surgery flow
* Fri Dec 11 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reattoll1.10
- surgery build: the complete phone-verified audio set rolled in from the
  mods-preport overlay (26 modules), making the boot-time bind-mount
  overlay redundant: the tfa9874 speaker sustain fix (true tfa98xx.cnt
  parse re-written at every POWER PRE_PMU, commit 80923b7; supersedes the
  1.8 MANSCONF payload), the q6asm NULL-guard, the q6voice call-audio
  port (q6voice-common/mvm/cvs/cvp/voice/voice-dai, commits 9222653d46b9
  + 998b447a0e07) and the 2026-12-10 codec/qdsp6 build set (supersedes
  the 1.9 M1 surgery payloads, their fixes carried in the cumulative
  tree). All 26 payloads sha256-pinned to the running bytes. Post-compose
  cleanup owed: disable luma-audio-mods.service (the overlay loader)
- Wed Dec 09 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reattoll1.9
- surgery build: module tree from the installed reatoll1.8 package,
  five modules replaced with the M1 audio bring-up builds (branch
  sm7125): snd-q6dsp-common with Q6DSP_MAX_CLK_ID 0x400, q6afe-clocks
  with the techpack LPASS_CLK_ID_TP_* table (the vamacro probe fix,
  required for the sound card), q6afe with the techpack-form clock
  enable and VA NPL pairing, and the VA/TX macro SoC DMIC clock path
  (unused by the current UCM, shipped for future island-DMIC work)
* Tue Dec 08 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reattoll1.8
- surgery build: module tree from the installed reatoll1.7 package,
  qcom-camss replaced with the variant-B build, snd-soc-tfa9874
  updated to the MANSCONF-fixed build, modules.* indexes regenerated
* Mon Dec 07 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reattoll1.7
- surgery build: snd-soc-tfa9874 added (NXP TFA9874 TFA2 DSP-less
  speaker amplifier), modules.* indexes regenerated with depmod
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.6
- surgery build: snd-q6dsp-common replaced with the build carrying the
  upstream clk_q6dsp_prepare fix (bd6e011c8121, backport 4feda81f604e)
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.4
- evdev is built in: without it the first boot has no /dev/input and
  the power key and touch are invisible to userspace
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.3
- WLED backlight built in, the Oplus sensor devinfo module
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.2
- g_serial is a module again: release boot images carry no console
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.1
- Modules of the reatoll port kernel 7.2.15-luma1-reatoll+ (Luma 7.2 base,
  the ported SM7125 patch series and the reatoll device drivers), zstd
  compressed, with touch, spi-geni-qcom and g_serial built in
