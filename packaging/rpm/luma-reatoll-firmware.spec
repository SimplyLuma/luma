# SPDX-License-Identifier: Apache-2.0
# Realme 6 Pro (reatoll) firmware for the shared ARM image. Only the Adreno
# 618 GMU and SQE microcode ships here, collected read-only from this own
# phone firmware store (sha256 recorded in devices/realme/reatoll/
# firmware.manifest); proprietary blobs are never published in source form.
# Wi-Fi (ath10k WCN3990) and Bluetooth (qca) come from the base image
# linux-firmware; the ADSP, CDSP, modem, venus, zap shader and touch
# firmware load at runtime from the stock vendor partition inside super,
# through msm-firmware-loader and make-dynpart-mappings
# (luma-reatoll-platform).
Name:           luma-reatoll-firmware
Version:        20261205
Release:        1.luma.1%{?dist}
Summary:        Firmware for the Realme 6 Pro
License:        LicenseRef-Fedora-Firmware
URL:            https://gitlab.com/arielrossolato/luma/-/tree/device/realme-reatoll
Source0:        reatoll-firmware.tar
BuildArch:      noarch

%description
Firmware the Realme 6 Pro kernel loads from /usr/lib/firmware: the Adreno 618
GMU firmware and SQE microcode. Everything else comes from the base image or
the stock vendor partition.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f usr/lib/firmware/qcom/a630_gmu.bin
test -f usr/lib/firmware/qcom/a630_sqe.fw

%build

%install
install -d %{buildroot}/usr/lib/firmware/qcom
cp -a usr/lib/firmware/qcom/a630_gmu.bin usr/lib/firmware/qcom/a630_sqe.fw %{buildroot}/usr/lib/firmware/qcom/
find %{buildroot} -type f -exec chmod 0644 {} +

%check
test "$(find %{buildroot} -type f | wc -l)" -eq 2

%files
/usr/lib/firmware/qcom/a630_gmu.bin
/usr/lib/firmware/qcom/a630_sqe.fw

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 20261205-1.luma.1
- Adreno 618 GMU firmware and SQE microcode for the reatoll port
