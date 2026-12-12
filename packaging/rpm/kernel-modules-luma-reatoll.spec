# SPDX-License-Identifier: GPL-2.0-only
# Kernel modules of the Realme 6 Pro (reatoll) kernel (SimplyLuma/linux
# branch sm7125). reatoll1.12 is a full-tree rebuild of the whole module
# set from the sm7125 branch carrying the samcday qseecom-tee series
# (46 patches, nura-proven on this SoC): the qseecom firmware layer and
# the TEE driver are built into the kernel (modules.builtin), and the
# goodix_fp_tee module powers/resets the GF3626 fingerprint sensor and
# forwards its interrupt as /dev/goodix_fp. The cumulative tree also
# carries all previously phone-verified audio payloads (tfa9874 sustain
# fix, q6asm NULL-guard, q6voice call-audio port, the 2026-12-10
# codec/qdsp6 set), so this build supersedes the 1.6-1.11 surgery
# flow. Source0 is the modules_install tree (zstd-compressed modules,
# no vmlinuz): the phone boots its own kernel from the boot partition.
# Touch (nt36xxx), its SPI controller (spi-geni-qcom), the input event
# interface (evdev) and the panel backlight (qcom-wled) are built in,
# so the first boot works before this package layers. The USB serial
# console (g_serial) is a module: release boot images carry no console.
# Release tag: canonical reatoll spelling (one t) since the 1.11
# rebuild; rpm ordering continues from the installed reatoll1.11.
%global kver 7.2.15-luma1-reatoll+
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none

Name:           kernel-modules-luma-reatoll
Version:        7.2.15
Release:        1.luma.reatoll1.12%{?dist}
Summary:        Kernel modules for the Realme 6 Pro kernel
License:        GPL-2.0-only
URL:            https://gitlab.com/arielrossolato/linux/-/tree/sm7125
Source0:        reatoll-kernel-modules.tar
ExclusiveArch:  aarch64
AutoReqProv:    no

%description
Loadable modules (and their modules.* indexes) for the Realme 6 Pro kernel
%{kver}, which boots from the phone boot partition. Full-tree rebuild of
the sm7125 branch with the qseecom-tee series: qseecom built in, the
goodix_fp_tee fingerprint helper module, and the complete phone-verified
audio set (tfa9874, q6asm, q6voice) carried in the cumulative tree.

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
# Fingerprint stack: the goodix_fp_tee helper module ships, and the
# qseecom firmware layer + TEE driver are built into the kernel
test -f $m/kernel/drivers/misc/goodix_fp_tee.ko.zst
grep -qx kernel/drivers/tee/qseecom/qseecomtee.ko $m/modules.builtin
grep -qx kernel/drivers/firmware/qcom/qcom_qseecom.ko $m/modules.builtin
# Phone-verified audio set from the cumulative tree
test -f $m/kernel/sound/soc/qcom/qdsp6/q6voice.ko.zst
sha256sum -c <<'SHAEOF'
292b09e715af7b4bba476988370a351681ba54881cdf664711e6a372e2236f23  %{buildroot}/usr/lib/modules/%{kver}/kernel/drivers/misc/goodix_fp_tee.ko.zst
01d41d6282dc64fde04a522b902d46f8cdbaa7432fc1cf7dab5ec2935f05ad01  %{buildroot}/usr/lib/modules/%{kver}/kernel/sound/soc/codecs/snd-soc-tfa9874.ko.zst
5833510a4f199b4071be98dc95b1635c33414218c4a1ecb546413b441996d052  %{buildroot}/usr/lib/modules/%{kver}/kernel/sound/soc/qcom/qdsp6/q6asm.ko.zst
09ca0482389c1f0c6881fcc7e840d52c86d6bd31ead44e2b878f67da7ce08f30  %{buildroot}/usr/lib/modules/%{kver}/kernel/sound/soc/qcom/qdsp6/q6voice-common.ko.zst
SHAEOF

%files
%dir /usr/lib/modules/%{kver}
/usr/lib/modules/%{kver}/kernel/
/usr/lib/modules/%{kver}/modules.*

%changelog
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
