# SPDX-License-Identifier: Apache-2.0
# Realme 6 Pro (reatoll) platform services for Luma: the postmarketOS
# msm-firmware-loader (MIT) that mounts the stock firmware partitions
# (including the dynamic vendor partition inside super, mapped by
# make-dynpart-mappings) and points the kernel firmware loader at them,
# the FastRPC udev rule, and the enablement of the Qualcomm remoteproc
# services: rmtfs and tqftpserv (luma-qcom-userspace), pd-mapper and
# hexagonrpcd. Also the reatoll first-boot hardware bring-up from the
# postmarketOS work: the sm8250 audio UCM, the socinfo values and registry
# symlink the ADSP sensor firmware needs, the Oplus sensor-devinfo modprobe
# softdep, the GPU devfreq floor and the libssc accelerometer mount matrix.
# Source0 is devices/realme/reatoll/platform/ as a tar of usr (scripts,
# units, drop-ins and configs, MIT-licensed, from postmarketOS). The
# reatoll bring-up modprobe blacklist keeps qrtr_smd (glink smem tx
# crash) and the camera stack out of the boot until they are fixed.
Name:           luma-reatoll-platform
Version:        0.3.0
Release:        1.luma.1%{?dist}
Summary:        Realme 6 Pro platform services for Luma
License:        MIT AND Apache-2.0
URL:            https://gitlab.com/arielrossolato/luma/-/tree/device/realme-reatoll
Source0:        reatoll-platform.tar
BuildArch:      noarch
BuildRequires:  systemd-rpm-macros
Requires:       bash
Requires:       device-mapper-libs
Requires:       findutils
Requires:       gawk
Requires:       grep
Requires:       hexagonrpcd
Requires:       make-dynpart-mappings
Requires:       pd-mapper
Requires:       rmtfs
Requires:       systemd
Requires:       tqftpserv
Requires:       util-linux

%description
Realme 6 Pro platform services on the shared Luma ARM image: the
postmarketOS msm-firmware-loader with the dynamic-partition mappings, and
the enablement of rmtfs, tqftpserv, pd-mapper and the hexagonrpcd FastRPC
servers for the ADSP and modem. Installed from the Realme 6 Pro device
repository as a client-side layer.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f root/usr/sbin/msm-firmware-loader.sh

%build

%install
cp -a root/. %{buildroot}/
# Enabled by the package itself: a preset applies only on first install,
# and rmtfs, tqftpserv, pd-mapper and the hexagonrpcd units come from other
# packages.
install -d %{buildroot}%{_unitdir}/multi-user.target.wants %{buildroot}%{_unitdir}/sysinit.target.wants
for unit in rmtfs tqftpserv pd-mapper hexagonrpcd-adsp-rootpd hexagonrpcd-adsp-sensorspd hexagonrpcd-sdsp msm-firmware-loader-unpack; do
  ln -s ../$unit.service %{buildroot}%{_unitdir}/multi-user.target.wants/$unit.service
done
ln -s ../msm-firmware-loader.service %{buildroot}%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod u+rw,go-w,go+rX {} +

%check
test -x %{buildroot}/usr/sbin/msm-firmware-loader.sh
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/pd-mapper.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
test -f %{buildroot}%{_unitdir}/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
test -f %{buildroot}%{_unitdir}/hexagonrpcd-adsp-sensorspd.service.d/20-reatoll-socinfo.conf
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/reatoll-gpu-floor.service
test -f %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
test -L %{buildroot}/usr/share/alsa/ucm2/conf.d/sm8250/Realme-reatoll.conf
test "$(cat %{buildroot}/usr/share/device-realme-reatoll/socinfo/hw_platform)" = IDP
test "$(cat %{buildroot}/usr/share/device-realme-reatoll/socinfo/platform_subtype)" = charm
grep -q 'softdep qcom_q6v5_pas pre: oplus_sensor_devinfo' %{buildroot}/usr/lib/modprobe.d/reatoll-sensors.conf
test -f %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf
grep -q 'blacklist qrtr_smd' %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf
grep -q 'TERT_MI2S_RX Audio Mixer MultiMedia1' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf

%files
/usr/sbin/msm-firmware-loader.sh
/usr/bin/msm-firmware-loader-unpack.sh
%{_unitdir}/msm-firmware-loader.service
%{_unitdir}/msm-firmware-loader-unpack.service
%{_unitdir}/pd-mapper.service
%{_unitdir}/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
%{_unitdir}/hexagonrpcd-adsp-sensorspd.service.d/10-msm-firmware-loader.conf
%{_unitdir}/hexagonrpcd-sdsp.service.d/10-msm-firmware-loader.conf
%{_unitdir}/multi-user.target.wants/rmtfs.service
%{_unitdir}/multi-user.target.wants/tqftpserv.service
%{_unitdir}/multi-user.target.wants/pd-mapper.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-rootpd.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-sensorspd.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-sdsp.service
%{_unitdir}/multi-user.target.wants/msm-firmware-loader-unpack.service
%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
/usr/lib/udev/rules.d/10-fastrpc.rules
%{_unitdir}/hexagonrpcd-adsp-sensorspd.service.d/20-reatoll-socinfo.conf
%{_unitdir}/reatoll-gpu-floor.service
%{_unitdir}/multi-user.target.wants/reatoll-gpu-floor.service
%{_unitdir}/iio-sensor-proxy.service.d/10-reatoll.conf
/usr/lib/modprobe.d/reatoll-sensors.conf
/usr/lib/modprobe.d/reatoll-bringup.conf
/usr/lib/udev/rules.d/81-libssc-realme-reatoll.rules
/usr/share/alsa/ucm2/Realme/reatoll/reatoll.conf
/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
/usr/share/alsa/ucm2/conf.d/sm8250/Realme-reatoll.conf
/usr/share/device-realme-reatoll/socinfo/hw_platform
/usr/share/device-realme-reatoll/socinfo/platform_subtype
/usr/share/device-realme-reatoll/socinfo/platform_subtype_id
/usr/share/device-realme-reatoll/socinfo/platform_version
/usr/share/device-realme-reatoll/socinfo/revision

%changelog
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.3.0-1.luma.1
- reatoll bring-up modprobe blacklist: qrtr_smd (glink smem tx crash)
  and the camera stack stay out of the boot until they are fixed
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.2.0-1.luma.1
- sm8250 audio UCM, ADSP sensor socinfo + registry symlink, the Oplus
  sensor-devinfo softdep, the GPU devfreq floor and the libssc mount
  matrix: the reatoll hardware that must work on the first boot
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.1.0-1.luma.1
- msm-firmware-loader, the FastRPC rule and the remoteproc service
  enablement for the reatoll port
