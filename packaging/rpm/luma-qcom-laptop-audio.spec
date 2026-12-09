# SPDX-License-Identifier: Apache-2.0
#
# AudioReach topologies and UCM profiles for Snapdragon laptops whose sound
# card linux-firmware and alsa-ucm do not cover yet. Topologies are built from
# linux-msm/audioreach-topology at the commit pinned below (boards.tsv lists
# them). Shipped in device repositories ([device_repo] install), not in the
# generic ARM image. Built by scripts/packages/build-luma-qcom-laptop-audio.sh.
#
# Speakers: only boards marked "on" in boards.tsv get a Speaker device. A
# "validating" board's topology already routes every WSA path through the
# ADSP's speaker protection (topology-patches/), whose tuning
# luma-speaker-cal builds on the machine from the vendor ACDB the installer
# put in /etc/luma/device-firmware (never shipped); luma-speaker-guard checks
# the VI feedback and mutes on a fault.

%global use_source_date_epoch_as_buildtime 1

%global audioreach_commit 592149f12d1606ba905f4a70dfa4d436c3aac160
%global audioreach_sha256 75c497d5671adbd55be69602c25dd0727f697352707780100448f50c663180e0

Name:           luma-qcom-laptop-audio
Version:        1
Release:        1.luma.4%{?dist}
Summary:        AudioReach topologies and UCM profiles for Snapdragon laptops
License:        BSD-3-Clause AND Apache-2.0
URL:            https://github.com/linux-msm/audioreach-topology
Source0:        https://github.com/linux-msm/audioreach-topology/archive/%{audioreach_commit}/audioreach-topology-%{audioreach_commit}.tar.gz
Source1:        luma-qcom-laptop-audio.tar.gz

BuildArch:      noarch
BuildRequires:  alsa-topology-utils
BuildRequires:  m4
BuildRequires:  patch
BuildRequires:  python3
BuildRequires:  systemd-rpm-macros
Requires:       alsa-ucm >= 1.2.16.1
Requires:       alsa-utils
# The speaker protection topology relies on the 7.3.6-6 kernel: it loads the
# calibration file and refuses SP graphs without it, sends the VI control
# link, runs the WSA VI backend and gates WSA playback on VI. An older kernel
# would ignore the calibration tokens and run SP untuned.
Requires:       kernel-zenbook-a16 >= 7.3.6-6
Requires:       python3
%{?systemd_requires}

%description
AudioReach DSP topologies for Snapdragon X and X2 laptop sound cards, built
from linux-msm/audioreach-topology, and Luma's ALSA UCM profiles for them.
Internal microphones are enabled. DisplayPort/HDMI audio is not exposed yet,
and speakers stay off on boards without speaker protection. Includes the
speaker protection calibration builder (luma-acdb-extract, run on the
machine against its own vendor ACDB) and the luma-speaker-guard watchdog.

%prep
%setup -q -c -T -a 0 -a 1
mv audioreach-topology-%{audioreach_commit} audioreach-topology
for patch in qcom-laptop-audio/topology-patches/*.patch; do
  patch -d audioreach-topology -p1 --fuzz=0 --no-backup-if-mismatch -i "$PWD/$patch"
done

%build
grep -v '^#' qcom-laptop-audio/boards.tsv | while IFS=$'\t' read -r source firmware speakers amps acdb_path acdb_sha256 sp_subgraph sp_map sp_tags vi_rate; do
  [ -n "$source" ] || continue
  [ -n "$vi_rate" ] || { echo "boards.tsv: $source: want 10 columns" >&2; exit 1; }
  name=$(basename "$source" .m4)
  (cd audioreach-topology && m4 -I . "$source") > "$name.conf"
  alsatplg -c "$name.conf" -o "$name-tplg.bin"
  alsatplg -d "$name-tplg.bin" -o "$name.decoded.conf"
  # The same board with the stock (unprotected) WSA playback subgraph, for
  # the %%check negative test.
  if [ "$speakers" != off ]; then
    sed 's/subgraph-device-codec-dma-playback-sp\.m4/subgraph-device-codec-dma-playback.m4/' \
      "audioreach-topology/$source" > "$name.unprotected.m4"
    (cd audioreach-topology && m4 -I . "../$name.unprotected.m4") > "$name.unprotected.conf"
    alsatplg -c "$name.unprotected.conf" -o "$name.unprotected-tplg.bin"
    alsatplg -d "$name.unprotected-tplg.bin" -o "$name.unprotected.decoded.conf"
  fi
done

%install
grep -v '^#' qcom-laptop-audio/boards.tsv | while IFS=$'\t' read -r source firmware rest; do
  [ -n "$source" ] || continue
  install -D -m 0644 "$(basename "$source" .m4)-tplg.bin" "%{buildroot}%{_prefix}/lib/firmware/updates/$firmware"
done
install -d %{buildroot}%{_datadir}/alsa
cp -a qcom-laptop-audio/ucm2 %{buildroot}%{_datadir}/alsa/
sp=qcom-laptop-audio/speaker-protection
install -D -m 0644 qcom-laptop-audio/boards.tsv %{buildroot}%{_datadir}/luma/qcom-laptop-audio/boards.tsv
install -D -m 0644 qcom-laptop-audio/speaker-guard.json %{buildroot}%{_datadir}/luma/qcom-laptop-audio/speaker-guard.json
install -D -m 0644 $sp/luma_acdb.py %{buildroot}%{_libexecdir}/luma/speaker-protection/luma_acdb.py
for tool in luma-acdb-extract luma-speaker-cal luma-speaker-guard; do
  install -D -m 0755 $sp/$tool %{buildroot}%{_libexecdir}/luma/speaker-protection/$tool
done
for unit in luma-speaker-cal.service luma-speaker-guard.service; do
  install -D -m 0644 qcom-laptop-audio/systemd/$unit %{buildroot}%{_unitdir}/$unit
done
install -D -m 0644 qcom-laptop-audio/systemd/90-luma-speaker-protection.preset \
  %{buildroot}%{_presetdir}/90-luma-speaker-protection.preset

%check
python3 qcom-laptop-audio/check-topology.py GLYMUR-ASUS-Zenbook-A16-UX3607OA.decoded.conf \
  qcom-laptop-audio/ucm2/Qualcomm/glymur/luma/ZenbookA16-HiFi.conf
# The A16 is not proven yet: no Speaker device.
awk -F'\t' '$1 ~ /GLYMUR-ASUS-Zenbook-A16-UX3607OA/ && $3 != "on" { found = 1 } END { exit !found }' \
  qcom-laptop-audio/boards.tsv
python3 qcom-laptop-audio/check-ucm-speakers.py qcom-laptop-audio/boards.tsv \
  $(find %{buildroot}%{_datadir}/alsa/ucm2 -name '*.conf')
grep -v '^#' qcom-laptop-audio/boards.tsv | while IFS=$'\t' read -r source firmware speakers rest; do
  [ -n "$source" ] || continue
  name=$(basename "$source" .m4)
  python3 qcom-laptop-audio/check-sp-topology.py qcom-laptop-audio/boards.tsv "$name" "$name.decoded.conf"
  if [ "$speakers" != off ]; then
    if python3 qcom-laptop-audio/check-sp-topology.py qcom-laptop-audio/boards.tsv "$name" \
        "$name.unprotected.decoded.conf" 2>/dev/null; then
      echo "$name: unprotected topology accepted" >&2
      exit 1
    fi
    SP_DECODED=$PWD/$name.decoded.conf SP_UNPROTECTED=$PWD/$name.unprotected.decoded.conf \
      SP_BOARDS=$PWD/qcom-laptop-audio/boards.tsv SP_BOARD=$name \
      python3 -m unittest discover -s qcom-laptop-audio -p 'test_check_sp_topology.py' -v
  fi
done
python3 -m unittest discover -s qcom-laptop-audio/speaker-protection -p 'test_*.py' -v
grep -q 'Qualcomm/glymur/luma/ASUS-Zenbook-A16-UX3607OA.conf' \
  '%{buildroot}%{_datadir}/alsa/ucm2/conf.d/glymur/ASUSTeKCOMPUTERINC.-ZenbookA16UX3607OA-1.0-UX3607OA.conf'

%post
%systemd_post luma-speaker-cal.service luma-speaker-guard.service

%preun
%systemd_preun luma-speaker-cal.service luma-speaker-guard.service

%postun
%systemd_postun_with_restart luma-speaker-guard.service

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
%dir %{_datadir}/luma
%{_datadir}/luma/qcom-laptop-audio
%dir %{_libexecdir}/luma
%{_libexecdir}/luma/speaker-protection
%{_unitdir}/luma-speaker-cal.service
%{_unitdir}/luma-speaker-guard.service
%{_presetdir}/90-luma-speaker-protection.preset

%changelog
* Tue Dec 08 2026 Luma <packages@simplyluma.com> - 1-1.luma.4
- A16 topology: speaker protection on the only WSA playback path, VI sense
  subgraph (WSA_CODEC_DMA_TX_0, 8 ch S32_LE) with a MultiMedia8 tap
- boards.tsv: speaker protection columns; A16 speakers validating
- luma-speaker-cal: calibration file from the machine's own vendor ACDB
- luma-speaker-guard: VI feedback watchdog, mutes and holds on a fault
- Build checks: protected paths, VI links, tap format, board instance ids
- Requires kernel-zenbook-a16 7.3.6-6 (WSA VI DAI link, calibration file)

* Tue Dec 08 2026 Luma <packages@simplyluma.com> - 1-1.luma.3
- A16 HiFi: drop the DisplayPort devices; their PCMs fail to open without a
  route, which made PipeWire reject the whole HiFi profile (no microphones)
- Check that every UCM device PCM has a backend route in the verb

* Sun Dec 06 2026 Luma <packages@simplyluma.com> - 1-1.luma.2
- Check UCM PCM device numbers against the topology PCM ids

* Sun Dec 06 2026 Luma <packages@simplyluma.com> - 1-1.luma.1
- ASUS Zenbook A16 (UX3607OA): topology, microphones and DisplayPort/HDMI
