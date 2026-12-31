# SPDX-License-Identifier: Apache-2.0
# Realme 6 Pro (reatoll) firmware for the shared ARM image. The payload is
# reatoll-firmware.tar, which currently packages STOCK VENDOR-EXTRACTED
# blobs collected read-only from this own phone firmware store (sha256
# recorded in devices/realme/reatoll/firmware.manifest) -- NOT source-built
# replacements. See docs/devices/reatoll/BLOB_AUDIT.md for the full
# mandatory-vendor-blob inventory and the stock-identical vs source-built
# distinction. The files that ship here are:
#   - Adreno 618 GMU microcode (qcom/a630_gmu.bin)
#   - Adreno 618 SQE microcode (qcom/a630_sqe.fw)
#   - Novatek NT36672C in-cell touch firmware (novatek_nt36672c_jdi_fw.bin)
#   - Goodix GF3626 QSEE trustlet: goodixfp.b00-b07 + goodixfp.mdt, shipped
#     under qcom/sm7125/reatoll/ with /usr/lib/firmware/goodixfp.* symlinks
#     so both request paths resolve
# Proprietary blobs are never published in source form. Wi-Fi (ath10k
# WCN3990) and Bluetooth (qca) come from the base image linux-firmware;
# the ADSP, CDSP, modem, venus and zap shader firmware load at runtime
# from the stock vendor partition inside super, through msm-firmware-loader
# and make-dynpart-mappings (luma-reatoll-platform). The touch firmware
# sits on no stock partition (the vendor partition only carries the QDCM
# calibration XMLs), so the kit ships it and the kernel finds it through
# the default /lib/firmware search path.
#
# NEVR MISMATCH (Beta 2, observed 2026-12-25): the deployed phone runs
# luma-reatoll-firmware 20261223-1.luma.sourcebuilt1 while this spec still
# declares Version: 20261212 / Release: 1.luma.1. The deployed NEVR was
# produced outside this spec's Version/Release fields; reconcile through
# the ADR-056 merge-release workflow, not by hand-bumping Release: here.
#
# TODO(ADR-056): the Release: field intentionally carries the fixed
# 1.luma.1 value; scripts/os/release-at-merge.py substitutes @RELEASE@
# at merge time per docs/decisions/056-release-at-merge.md. Do not
# hand-bump Release: in this spec.
Name:           luma-reatoll-firmware
Version:        20261212
Release:        1.luma.1%{?dist}
Summary:        Firmware for the Realme 6 Pro
License:        LicenseRef-Fedora-Firmware
URL:            https://github.com/SimplyLuma/luma
Source0:        reatoll-firmware.tar
BuildArch:      noarch

%description
Firmware the Realme 6 Pro kernel loads from /usr/lib/firmware, currently
stock vendor-extracted blobs (not source-built replacements; see
docs/devices/reatoll/BLOB_AUDIT.md): the Adreno 618 GMU firmware
(qcom/a630_gmu.bin), the SQE microcode (qcom/a630_sqe.fw), the Novatek
NT36672C touch firmware (novatek_nt36672c_jdi_fw.bin; no stock partition
carries it), and the Goodix GF3626 QSEE trustlet (goodixfp.b00-b07 +
goodixfp.mdt under qcom/sm7125/reatoll/ with /usr/lib/firmware/goodixfp.*
symlinks). Everything else comes from the base image or the stock vendor
partition.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f usr/lib/firmware/qcom/a630_gmu.bin
test -f usr/lib/firmware/qcom/a630_sqe.fw
test -f usr/lib/firmware/novatek_nt36672c_jdi_fw.bin
for f in b00 b01 b02 b03 b04 b05 b06 b07 mdt; do
  test -f usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.$f
done

%build

%install
install -d %{buildroot}/usr/lib/firmware/qcom
cp -a usr/lib/firmware/qcom/a630_gmu.bin usr/lib/firmware/qcom/a630_sqe.fw %{buildroot}/usr/lib/firmware/qcom/
install -m 0644 usr/lib/firmware/novatek_nt36672c_jdi_fw.bin %{buildroot}/usr/lib/firmware/
install -d %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll
install -m 0644 usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.* %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/
for f in b00 b01 b02 b03 b04 b05 b06 b07 mdt; do
  ln -s qcom/sm7125/reatoll/goodixfp.$f %{buildroot}/usr/lib/firmware/goodixfp.$f
done
find %{buildroot} -type f -exec chmod 0644 {} +

%check
test "$(find %{buildroot} -type f | wc -l)" -eq 12
sha256sum -c <<'SHAEOF'
a271c2a8af2aae8901d74effa65c438f1e6ec54ad26e6bfa14364368d2844cd7  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b00
fa2c461103c51b7dd48989ff9b3a204b490aa8ce4361522a44cacf8f2348e0b5  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b01
ad38a0849df56c4564b643f7fbf1ce1ad4236916b02efc5352babdf663edae66  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b02
accb1dae4f2dde4c8b5e42df247824d9deb4a300b49b398a68a038e658a29f4d  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b03
69dc21d50d5ebe4544d0344d08b74aa2c59752473498abd143a57b644d0384fe  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b04
c160bd026f55ab3ccaa9b60dec41777f959af29e3f30818531579de8ba6b6db1  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b05
f4537c33766e764140f58999064101bce5d79702b6274d23b8c4d4e79c3bf6e7  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b06
9ed1b74a39939e603dc7e40399f4781397cb2769156ac36767bc89bd26825fa9  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b07
283cf07a75bb3a567b6ce4d68843c9a46ce7c8506051c94d17740b56dc3bd8e8  %{buildroot}/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.mdt
SHAEOF

%files
/usr/lib/firmware/qcom/a630_gmu.bin
/usr/lib/firmware/qcom/a630_sqe.fw
/usr/lib/firmware/novatek_nt36672c_jdi_fw.bin
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b00
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b01
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b02
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b03
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b04
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b05
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b06
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.b07
/usr/lib/firmware/qcom/sm7125/reatoll/goodixfp.mdt
/usr/lib/firmware/goodixfp.b00
/usr/lib/firmware/goodixfp.b01
/usr/lib/firmware/goodixfp.b02
/usr/lib/firmware/goodixfp.b03
/usr/lib/firmware/goodixfp.b04
/usr/lib/firmware/goodixfp.b05
/usr/lib/firmware/goodixfp.b06
/usr/lib/firmware/goodixfp.b07
/usr/lib/firmware/goodixfp.mdt

%changelog
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 20261212-1.luma.1
- Goodix GF3626 QSEE trustlet (goodixfp.b00-b07 + mdt, sha256-pinned in
  %check against firmware.manifest) for the qseecom fingerprint stack;
  shipped under qcom/sm7125/reatoll/ with /usr/lib/firmware/goodixfp.*
  symlinks so both request paths resolve
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 20261206-1.luma.1
- Novatek NT36672C touch firmware: it sits on no stock partition, so
  the kit ships it next to the Adreno GMU and SQE microcode
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 20261205-1.luma.1
- Adreno 618 GMU firmware and SQE microcode for the reatoll port
