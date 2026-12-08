# SPDX-License-Identifier: Apache-2.0
#
# AudioReach topologies and UCM profiles for Snapdragon laptops whose sound
# card linux-firmware and alsa-ucm do not cover yet. Topologies are built from
# linux-msm/audioreach-topology at the commit pinned below (boards.tsv lists
# them). Shipped in device repositories ([device_repo] install), not in the
# generic ARM image. Built by scripts/packages/build-luma-qcom-laptop-audio.sh.
#
# Speakers: boards marked "off" in boards.tsv get no Speaker device and no
# enabled WSA path. The vendor driver runs closed-loop speaker protection
# (VI sense); Linux has none for these amplifiers yet.

%global use_source_date_epoch_as_buildtime 1

%global audioreach_commit 592149f12d1606ba905f4a70dfa4d436c3aac160
%global audioreach_sha256 75c497d5671adbd55be69602c25dd0727f697352707780100448f50c663180e0

Name:           luma-qcom-laptop-audio
Version:        1
Release:        1.luma.3%{?dist}
Summary:        AudioReach topologies and UCM profiles for Snapdragon laptops
License:        BSD-3-Clause AND Apache-2.0
URL:            https://github.com/linux-msm/audioreach-topology
Source0:        https://github.com/linux-msm/audioreach-topology/archive/%{audioreach_commit}/audioreach-topology-%{audioreach_commit}.tar.gz
Source1:        luma-qcom-laptop-audio.tar.gz

BuildArch:      noarch
BuildRequires:  alsa-topology-utils
BuildRequires:  m4
BuildRequires:  python3
Requires:       alsa-ucm >= 1.2.16.1

%description
AudioReach DSP topologies for Snapdragon X and X2 laptop sound cards, built
from linux-msm/audioreach-topology, and Luma's ALSA UCM profiles for them.
Internal microphones are enabled. DisplayPort/HDMI audio is not exposed yet,
and speakers stay off on boards without speaker protection.

%prep
%setup -q -c -T -a 0 -a 1
mv audioreach-topology-%{audioreach_commit} audioreach-topology

%build
grep -v '^#' qcom-laptop-audio/boards.tsv | while IFS=$'\t' read -r source firmware speakers; do
  [ -n "$source" ] || continue
  name=$(basename "$source" .m4)
  (cd audioreach-topology && m4 -I . "$source") > "$name.conf"
  alsatplg -c "$name.conf" -o "$name-tplg.bin"
  alsatplg -d "$name-tplg.bin" -o "$name.decoded.conf"
done

%install
grep -v '^#' qcom-laptop-audio/boards.tsv | while IFS=$'\t' read -r source firmware speakers; do
  [ -n "$source" ] || continue
  install -D -m 0644 "$(basename "$source" .m4)-tplg.bin" "%{buildroot}%{_prefix}/lib/firmware/updates/$firmware"
done
install -d %{buildroot}%{_datadir}/alsa
cp -a qcom-laptop-audio/ucm2 %{buildroot}%{_datadir}/alsa/

%check
python3 qcom-laptop-audio/check-topology.py GLYMUR-ASUS-Zenbook-A16-UX3607OA.decoded.conf \
  qcom-laptop-audio/ucm2/Qualcomm/glymur/luma/ZenbookA16-HiFi.conf
grep -P '\toff$' qcom-laptop-audio/boards.tsv | grep -q GLYMUR-ASUS-Zenbook-A16-UX3607OA
python3 qcom-laptop-audio/check-ucm-speakers.py $(find %{buildroot}%{_datadir}/alsa/ucm2 -name '*.conf')
grep -q 'Qualcomm/glymur/luma/ASUS-Zenbook-A16-UX3607OA.conf' \
  '%{buildroot}%{_datadir}/alsa/ucm2/conf.d/glymur/ASUSTeKCOMPUTERINC.-ZenbookA16UX3607OA-1.0-UX3607OA.conf'

%files
%license audioreach-topology/LICENSE.BSD-3-Clause
%dir %{_prefix}/lib/firmware/updates
%dir %{_prefix}/lib/firmware/updates/qcom
%dir %{_prefix}/lib/firmware/updates/qcom/glymur
%{_prefix}/lib/firmware/updates/qcom/glymur/GLYMUR-ASUS-Zenbook-A16-UX3607OA-tplg.bin
%{_datadir}/alsa/ucm2/conf.d/glymur/ASUSTeKCOMPUTERINC.-ZenbookA16UX3607OA-1.0-UX3607OA.conf
%dir %{_datadir}/alsa/ucm2/Qualcomm/glymur/luma
%{_datadir}/alsa/ucm2/Qualcomm/glymur/luma/ASUS-Zenbook-A16-UX3607OA.conf
%{_datadir}/alsa/ucm2/Qualcomm/glymur/luma/ZenbookA16-HiFi.conf

%changelog
* Tue Dec 08 2026 Luma <packages@simplyluma.com> - 1-1.luma.3
- A16 HiFi: drop the DisplayPort devices; their PCMs fail to open without a
  route, which made PipeWire reject the whole HiFi profile (no microphones)
- Check that every UCM device PCM has a backend route in the verb

* Sun Dec 06 2026 Luma <packages@simplyluma.com> - 1-1.luma.2
- Check UCM PCM device numbers against the topology PCM ids

* Sun Dec 06 2026 Luma <packages@simplyluma.com> - 1-1.luma.1
- ASUS Zenbook A16 (UX3607OA): topology, microphones and DisplayPort/HDMI
