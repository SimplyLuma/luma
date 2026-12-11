# SPDX-License-Identifier: Apache-2.0
# Kernel modules of the Realme 6 Pro (reatoll) kernel (SimplyLuma/linux
# branch sm7125). Surgery build reatoll1.10: the module tree is taken from
# the installed reatoll1.9 package on the phone (/usr/lib/modules/%{kver},
# bind-mounted at /mnt/phoneusr inside the build chroot) and the entire
# phone-verified audio set from the mods-preport overlay is rolled in
# (26 modules), which makes the boot-time bind-mount overlay redundant:
#   - snd-soc-tfa9874: the speaker sustain fix, a true tfa98xx.cnt parse
#     (KEY1/KEY2 + 0x0c74 init + device-list + MUSIC_48000 bitfields)
#     re-written at every POWER PRE_PMU (commit 80923b7); supersedes the
#     reatoll1.8 MANSCONF payload (burst-then-silence was the amp manager
#     TDM LUT check failing ~150-260 ms into every stream)
#   - q6asm: the NULL-guard fix
#   - the q6voice port (M6 call audio over APR MVM/CVS/CVP): q6voice-common
#     q6mvm q6cvs q6cvp q6voice q6voice-dai (fork commits 9222653d46b9 +
#     998b447a0e07, the route-fixed q6voice-dai build) - NEW in the kit
#   - the 2026-12-10 codec/qdsp6 build set (wcd937x, lpass macros,
#     soundwire, q6adm/q6afe/q6afe-clocks/q6afe-dai/q6asm-dai/q6core/
#     q6routing/snd-q6dsp-common/snd-soc-sm8250/snd-soc-qcom-sdw): the
#     cumulative sm7125 tree, superseding the reatoll1.9 M1 surgery
#     payloads while carrying their fixes (techpack LPASS clock ids
#     dca03a85, q6afe clock enable d6e9219f, VA/TX DMIC clocks d025dcfb)
# All 26 payloads are sha256-pinned in %check to the exact bytes the phone
# has been running. depmod regenerates the indexes. The next full kernel
# build must regenerate a full Source0 tree and drop this surgery flow.
# NOTE: the release tag keeps the historical reattoll spelling (two t) so
# rpm sees reattoll1.10 as newer than the installed reattoll1.9; renaming
# to the canonical reatoll needs a deliberate rebuild + override replace
# (naming law, knowledge section 11).
%global kver 7.2.15-luma1-reatoll+
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none

Name:           kernel-modules-luma-reatoll
Version:        7.2.15
Release:        1.luma.reattoll1.10%{?dist}
Summary:        Kernel modules for the Realme 6 Pro kernel
License:        GPL-2.0-only
URL:            https://gitlab.com/arielrossolato/linux/-/tree/sm7125
Source0:        mods-audio-reatoll1.10.tar
ExclusiveArch:  aarch64
AutoReqProv:    no

%description
Loadable modules (and their modules.* indexes) for the Realme 6 Pro kernel
%{kver}, which boots from the phone boot partition. This build rolls the
complete phone-verified audio set into the kit: the tfa9874 speaker
sustain fix, the q6voice call-audio port (MVM/CVS/CVP + VoiceMMode1 DAI)
and the 2026-12-10 codec/qdsp6 build set, so the mods-preport bind-mount
overlay is no longer needed at boot.

%prep
test -f /mnt/phoneusr/lib/modules/%{kver}/modules.dep

%build

%install
rm -rf %{buildroot}
install -d %{buildroot}/usr/lib/modules
cp -a /mnt/phoneusr/lib/modules/%{kver} %{buildroot}/usr/lib/modules/
tar -xf %{SOURCE0} -C %{buildroot}/usr/lib/modules/%{kver}/kernel/
depmod -b %{buildroot}/usr %{kver}
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod u+rw,go-w,go+rX {} +

%check
m=%{buildroot}/usr/lib/modules/%{kver}
test ! -e $m/vmlinuz && test ! -e $m/initramfs.img && test ! -e $m/aboot.img
test -f $m/kernel/fs/overlayfs/overlay.ko.zst
test $(find $m/kernel -name '*.ko.zst' | wc -l) -gt 300
grep -qx kernel/drivers/input/touchscreen/nt36xxx_spi_ts.ko $m/modules.builtin
grep -qx kernel/drivers/spi/spi-geni-qcom.ko $m/modules.builtin
grep -qx kernel/drivers/input/evdev.ko $m/modules.builtin
test -f $m/kernel/drivers/usb/gadget/legacy/g_serial.ko.zst
! grep -qx kernel/drivers/usb/gadget/legacy/g_serial.ko $m/modules.builtin
grep -qx kernel/drivers/video/backlight/qcom-wled.ko $m/modules.builtin
test -f $m/kernel/drivers/soc/qcom/oplus-sensor-devinfo.ko.zst
! grep -qx kernel/drivers/soc/qcom/oplus-sensor-devinfo.ko $m/modules.builtin
# The reatoll1.8 qcom-camss payload still carried by the tree
sha256sum $m/kernel/drivers/media/platform/qcom/camss/qcom-camss.ko.zst | grep -q 77d2ff8d478116866868ea4f283c56194f01ae83f40ad92153cff09c2135e727
grep -q 'kernel/drivers/media/platform/qcom/camss/qcom-camss.ko.zst' $m/modules.dep
# The reatoll1.10 audio payloads (phone-verified overlay bytes)
sha256sum $m/kernel/sound/soc/codecs/snd-soc-tfa9874.ko.zst  | grep -q f8cf64eb39c057659d5b5e4b006c15d49ecc17263866be48f37a67a4466b83b6
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6asm.ko.zst        | grep -q a44d055485c02c85f9bfb0c0fdfc53865eca06c655793cb6b8d50bb16eece702
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6voice-common.ko.zst | grep -q 255ccffef4d44eadbaa3c4a6acce92b65f4f0a160b522594253ecc6dabaece4a
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6mvm.ko.zst        | grep -q fefc5f749d98508b687628a53350df8e41b471412f101ea7284b53ef7af52a2f
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6cvs.ko.zst        | grep -q 67191cf9e6fdc9e15095d0db12a507eaf880247f2a96ad5618d675085b5f5312
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6cvp.ko.zst        | grep -q b9d062872866fa3c60891ab1799a6600e42b064b1b84f4f324fe60e2ef9b9517
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6voice.ko.zst      | grep -q 1494484fbf0485c9859574bde09d1a92065ac0a5c3d93d02c5c4439b28a6f5f9
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6voice-dai.ko.zst  | grep -q bd85e02f02d87b39a213fc2b54081d0832f2e9ce0b36e82a7e69e978af279484
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6adm.ko.zst        | grep -q ce84799c28c6d598109c737b157a95625c1aa0651034c43c64cbd0c3cedf1ef6
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6afe.ko.zst        | grep -q 6589722357bc581c41bb1d0e75e18c66c67d3977bd8041d489824d53dccec240
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6afe-clocks.ko.zst | grep -q d1ea1da8acf6f3689326c0c61c3787b369dccd23392e534889520245368479d2
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6afe-dai.ko.zst    | grep -q cc1dfcbb2f0e61a8fd3bd42af304723539e24122ba1d98c7db89823d936d9dd4
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6asm-dai.ko.zst    | grep -q 8e4c2120695b050eb05fb04cd1a589b91638ac9c677b3ab9fa3b04b3c55a17a1
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6core.ko.zst       | grep -q 178ee06e8c70733a8b9eea6dca9fc1bfb2e8639e39481f450eef606f113c972c
sha256sum $m/kernel/sound/soc/qcom/qdsp6/q6routing.ko.zst    | grep -q 38700591822fc51458aa01dbbe70d7ea5a0d4b1d989ac8415aada525b12d2a16
sha256sum $m/kernel/sound/soc/qcom/qdsp6/snd-q6dsp-common.ko.zst | grep -q 53f562cf814663fe2609f3f331d03fa31a3abef734843c10af61ec8e28f944aa
sha256sum $m/kernel/sound/soc/qcom/snd-soc-sm8250.ko.zst    | grep -q 1ee090a8cdaa19d9527a1e4277d641cf3cffe2681fedade3476e19e7cff830bf
sha256sum $m/kernel/sound/soc/qcom/snd-soc-qcom-sdw.ko.zst   | grep -q 20a9ecf74569e65929353938b4bd1de531b235b9c5dc626ab4f2aa24e8ef31d2
sha256sum $m/kernel/sound/soc/codecs/snd-soc-wcd937x.ko.zst | grep -q f3b98cd31bb1a239bc3ce9b57da598f6ea8654413144fe87dc1231c485521807
sha256sum $m/kernel/sound/soc/codecs/snd-soc-wcd937x-sdw.ko.zst | grep -q 083ec9b078e664e870defad656275ee75698bc58b096174a931ed912de7b98f0
sha256sum $m/kernel/sound/soc/codecs/snd-soc-lpass-macro-common.ko.zst | grep -q 420e865082317780c3844b79fc51e9ec23258dce6caae3cacb13350e9afbc024
sha256sum $m/kernel/sound/soc/codecs/snd-soc-lpass-rx-macro.ko.zst | grep -q 9a185c58f680525fe943a12d159900a68adb4d5c424c5a81e9ca087018409937
sha256sum $m/kernel/sound/soc/codecs/snd-soc-lpass-tx-macro.ko.zst | grep -q bacee6b1b63bbf13f62ec33008440aaad412721cad202434364502d134452604
sha256sum $m/kernel/sound/soc/codecs/snd-soc-lpass-va-macro.ko.zst | grep -q cd16d80c926c79b9e8e4a826f75493c8fee16c5a0c0f984ab1fa46fa12c7808a
sha256sum $m/kernel/drivers/soundwire/soundwire-bus.ko.zst  | grep -q 0352dbbebd1e8c494a22641faf889373fcada47e11c720e0f9f286b7dafa98a4
sha256sum $m/kernel/drivers/soundwire/soundwire-qcom.ko.zst | grep -q 683917fc6d783c6dae337959761e71d8e89caf9eacbc4f1191913a02b6afa98b
# The q6voice port is indexed by depmod
for f in q6voice-common q6mvm q6cvs q6cvp q6voice q6voice-dai; do
  grep -q "kernel/sound/soc/qcom/qdsp6/$f.ko.zst" $m/modules.dep
done
grep -q 'kernel/sound/soc/codecs/snd-soc-tfa9874.ko.zst' $m/modules.dep
grep -q 'snd_soc_tfa9874' $m/modules.alias

%files
%dir /usr/lib/modules/%{kver}
/usr/lib/modules/%{kver}/kernel/
/usr/lib/modules/%{kver}/modules.*

%changelog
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
