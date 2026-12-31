# SPDX-License-Identifier: GPL-2.0-only
# Kernel modules of the Realme 6 Pro (reatoll) kernel, release reatoll1.24.
# The payload is the phone-installed K3 reatoll1.23 module set with only
# s5k3m5.ko replaced by the validated camera fix. Image source head:
# 7858e675021109dc71d185721594d425f5417ec3. Camera module source head:
# 3829a35b3219c33ecbb6de45d76da51fa71e57b0.
# Config SHA-256:
# d9965d7836334d86de06ff6f7e1a0558068ce6c04e34da81454791f477063e01.
# Unchanged running Image.gz SHA-256:
# 223babc65100d79af3423713a24eb5657651b5a3013c77fc56fadd7c9772c759; MD5: f905010abd38acb285df265ed59b6411.
# The recipe verifies those build-tree anchors and the complete module
# manifest before and after rpmbuild. Source0 is generated from the verified
# modules_install tree and is never committed. The SRPM embeds this generated
# archive and is local-only, not a publication candidate. Packaging does not
# recompile the payload or claim cross-host binary reproducibility. The phone
# boots its kernel from the boot partition; this RPM carries no vmlinuz,
# initramfs or boot image, and this module-only update does not flash boot.
%global kver 7.2.15-luma1-reatoll+
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none
%global dist .fc44^staging.k3.20261227.01

Name:           kernel-modules-luma-reatoll
Version:        7.2.15
Release:        1.luma.reatoll1.24%{?dist}
Summary:        Kernel modules for the Realme 6 Pro kernel
License:        GPL-2.0-only
URL:            https://github.com/arielrossolato/linux
Source0:        reatoll-kernel-modules.tar
Source1:        kernel-modules-luma-reatoll-1.24.modules.sha256
ExclusiveArch:  aarch64
AutoReqProv:    no

%description
Loadable modules (and their modules.* indexes) for the Realme 6 Pro kernel
%{kver}, which boots from the phone boot partition. The reatoll1.24 payload
has 806 zstd-compressed, unsigned modules: the installed K3 reatoll1.23
baseline with only the validated s5k3m5 camera module replaced. The unchanged
running Image.gz comes from source head
7858e675021109dc71d185721594d425f5417ec3; the camera module comes from source head
3829a35b3219c33ecbb6de45d76da51fa71e57b0. The recipe pins the build tree's .config
(SHA-256
d9965d7836334d86de06ff6f7e1a0558068ce6c04e34da81454791f477063e01) and Image.gz (SHA-256
223babc65100d79af3423713a24eb5657651b5a3013c77fc56fadd7c9772c759, MD5
f905010abd38acb285df265ed59b6411).
Source1 pins every module, including s5k3m5, fastrpc, goodix_fp_tee, tfa9874,
q6asm and q6voice-common; %check rejects any missing, extra or changed payload
file; exactly 806 modules and 14 named modules.* indexes are allowed. The
camera module keeps the phone-verified s5k3m5 name and the never-deployed
s5k3m5sx stays out. This module-only update does not flash the boot partition.
The RPM header is not claimed to be byte-identical to any archived phone RPM.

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
check_tmp=$(mktemp -d)
trap 'rm -rf "$check_tmp"' EXIT
test ! -e $m/vmlinuz && test ! -e $m/initramfs.img && test ! -e $m/aboot.img
test -f $m/kernel/fs/overlayfs/overlay.ko.zst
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
# Phone-verified camera lineage: the donor DTB binds samsung,s5k3m5 and the
# running v24 kernel builds s5k3m5; the never-deployed s5k3m5sx stays out
test -f $m/kernel/drivers/media/i2c/s5k3m5.ko.zst
test ! -e $m/kernel/drivers/media/i2c/s5k3m5sx.ko.zst
# Complete clean R9 payload: every compressed module is pinned.
(cd "$m" && sha256sum --check --strict --quiet %{SOURCE1})
# Independent critical pins: a regenerated Source1 cannot silently move these.
(
  cd "$m"
  sha256sum --check --strict --quiet - <<'PINS'
8d7334a2914ee73a56038c83dbbfeab46d474e1a09450a9f9e3fc3c6df88b396  kernel/drivers/media/i2c/s5k3m5.ko.zst
efc8b02aeb6830719a8e68d3b69deab1e25696caffe33b675cd0bde8e05d631d  kernel/drivers/misc/fastrpc.ko.zst
a03af4bd0bacd4a1059f11c548f0e6349ccf6622c59d69b2caca87c81f3f2f1f  kernel/drivers/misc/goodix_fp_tee.ko.zst
e6c1d3720a5ef7bb7c771351429680b52dde6fd806a8b559775b4bfa44df2eb3  kernel/drivers/usb/gadget/legacy/g_serial.ko.zst
9bb31c38b39103f0cb9b260ec1109e154fc7333b978e4708fd9b6ca3b3699407  kernel/sound/soc/codecs/snd-soc-tfa9874.ko.zst
3212d7068ec50a1da66fb8f688ad7a7507d04b18e357f47fa0aeda3fd9e364bd  kernel/sound/soc/qcom/qdsp6/q6asm.ko.zst
2fd0141af18c205f5f9563bd9491f1b3e7452b26d182655ec81fdc44f3ec6c25  kernel/sound/soc/qcom/qdsp6/q6voice-common.ko.zst
PINS
)
# Reject every payload file outside the 806-module plus 14-index allowlist.
{
  awk '{print $2}' %{SOURCE1}
  printf '%s\n' modules.alias \
    modules.alias.bin \
    modules.builtin \
    modules.builtin.alias.bin \
    modules.builtin.bin \
    modules.builtin.modinfo \
    modules.dep \
    modules.dep.bin \
    modules.devname \
    modules.order \
    modules.softdep \
    modules.symbols \
    modules.symbols.bin \
    modules.weakdep
} | LC_ALL=C sort > "$check_tmp/expected"
(cd "$m" && find . -type f -printf '%%P\n' | LC_ALL=C sort) > "$check_tmp/actual"
diff -u "$check_tmp/expected" "$check_tmp/actual"
test "$(wc -l < "$check_tmp/actual")" -eq 820

%files
%dir /usr/lib/modules/%{kver}
/usr/lib/modules/%{kver}/kernel/
/usr/lib/modules/%{kver}/modules.*

%changelog
* Sun Dec 27 2026 Mistral Vibe <vibe@mistral.ai> - 7.2.15-1.luma.reatoll1.24
- Fix s5k3m5 shared-VDDD power sequencing and runtime PM suspend
- Keep the running K3 Image unchanged; replace only the validated camera module

* Thu Dec 24 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.22
- Package the native-rebuild module set that matches the running kernel:
  the build tree's Image.gz (sha256 514b8bab...) is the kernel payload of
  the phone-proven v24 boot image (md5 4aceb8d1), built from linux source
  head 5d960993 with the donor-derived config (sha256 d9965d78). Revert
  the never-deployed s5k3m5sx camera rename: the flashed donor DTB binds
  samsung,s5k3m5, the running module is s5k3m5, and the camera E2E gate
  (reatoll1.10 lineage) passed with s5k3m5. Drop the erofs pin: EROFS is
  unset in the donor config and the 1.21 manifest never listed it. The
  seven critical %%check pins carry fresh native-rebuild hashes. The
  1.21 R9 manifest stays in the tree as historical evidence.

* Thu Dec 24 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.21
- Pin seven critical module paths directly in %%check (camera, fastrpc,
  fingerprint, g_serial and call audio) so a regenerated Source1 cannot
  silently move them. Beta 2 keeps the phone-proven R9/1.21 recipe; the
  r13r7-beta1 manifest remains historical evidence only.
* Sun Dec 20 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 7.2.15-1.luma.reatoll1.21
- Pin final DTB-source head ee3d79f8a9fd and record separate R9
  module-build head 1ad0531486dd. Resolve all four config fragments,
  including the reatoll parity fragment. Require a reviewed raw config
  digest and normalized parity with R9 config SHA-256
  d5d8d2157dd6f4f1851f3991ae26e9a44fbd3f8fccbc88469a9f231970ed4e1b;
  only the recorded toolchain-detection keys may differ.
- Verify the clean R9 payload's complete 806-module SHA-256 manifest before
  and after rpmbuild. All 805 shared paths have fresh R9 hashes; the only
  path exception is the intentional s5k3m5 to s5k3m5sx camera rename.
- Restrict the complete payload to those modules and 14 named modules.*
  indexes. Record that packaging neither performs nor verifies the separate
  R9 compile. Packaging does not recompile the payload; the
  hardware gate remains open.
- Escape the payload find format for RPM macro expansion and pin the
  reviewed spec digest in recipe v5.
  No modules, archives or boot images are committed. The SRPM and generated
  module archive are local-only; no phone installation was performed.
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
