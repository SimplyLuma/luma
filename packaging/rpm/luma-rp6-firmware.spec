# SPDX-License-Identifier: Apache-2.0
# Retroid Pocket 6 firmware for the shared ARM image: the files of
# devices/retroidpocket/rp6/firmware.manifest at the paths its device tree asks
# for (the audio and compute DSPs, the speaker amplifier profile and the
# AudioReach topology of the "AYN-Odin2" sound card). Source0 is that set as a
# tar of usr/lib/firmware (scripts/devices/build-device-firmware-package.sh
# checks it against the manifest). The Adreno 740 microcode and zap shader and
# the WCN7850 Wi-Fi and Bluetooth files are linux-firmware in the base image.
Name:           luma-rp6-firmware
Version:        20261122
Release:        1.luma.1%{?dist}
Summary:        Firmware for the Retroid Pocket 6
License:        LicenseRef-Fedora-Firmware
URL:            https://github.com/ROCKNIX/extra-firmware
Source0:        rp6-firmware.tar
Source1:        firmware.manifest
BuildArch:      noarch
Requires:       linux-firmware

%description
Firmware the Retroid Pocket 6 kernel loads that the base image does not
carry: the audio and compute DSPs, the speaker amplifier profile and the
sound card topology. Installed from the Retroid Pocket 6 device repository.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}

%build

%install
install -d %{buildroot}/usr/lib/firmware
cp -a usr/lib/firmware/. %{buildroot}/usr/lib/firmware/
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod 0644 {} +

%check
# Exactly the manifest's files, at their installed paths, with their digests.
fw=%{buildroot}/usr/lib/firmware
files=0
while IFS="$(printf '\t')" read -r kind mode digest relative target; do
  [ "$kind" = F ] || continue
  echo "$digest  $fw/$relative" | sha256sum -c --quiet -
  files=$((files + 1))
done <%{SOURCE1}
test "$files" = "$(sed -n '1s/^H\t\([0-9]*\)\t.*/\1/p' %{SOURCE1})"
test "$files" = "$(find $fw -type f | wc -l)"

%files
/usr/lib/firmware/qcom/sm8550/AYN-Odin2-tplg.bin
/usr/lib/firmware/qcom/sm8550/ayntec/
/usr/lib/firmware/qcom/sm8550/retroidpocket/

%changelog
* Sun Nov 22 2026 Project Luma <maintainers@projectluma.org> - 20261122-1.luma.1
- The six files the Retroid Pocket 6 device tree asks for beyond
  linux-firmware.
