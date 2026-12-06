# SPDX-License-Identifier: Apache-2.0
# Realme 6 Pro (reatoll) platform services for Luma: the postmarketOS
# msm-firmware-loader (MIT) that mounts the stock firmware partitions
# (including the dynamic vendor partition inside super, mapped by
# make-dynpart-mappings) and points the kernel firmware loader at them,
# the FastRPC udev rule, and the enablement of the Qualcomm remoteproc
# services: rmtfs and tqftpserv (luma-qcom-userspace) and the hexagonrpcd
# FastRPC servers. No pd-mapper: the reatoll kernel carries
# CONFIG_QCOM_PD_MAPPER=y and the in-kernel protection domain mapper
# already answers servreg-loc. Also the reatoll first-boot hardware
# bring-up from the postmarketOS work: the sm8250 audio UCM, the socinfo
# values and registry symlink the ADSP sensor firmware needs, the Oplus
# sensor-devinfo modprobe softdep, the GPU devfreq floor and the libssc
# accelerometer mount matrix. The SSC sensors boot chain: the modem and
# CDSP remoteprocs are stopped before qrtr-smd loads (the known glink
# smem tx crash), the hexagonrpc layout is rebuilt on the tmpfs, the
# sensors protection domain server restarts until the SSC service
# registers and iio-sensor-proxy self-heals behind it.
# The greeter is gated on the sensors being reachable, so mutter computes
# panel-orientation-managed with the accelerometer already discovered.
# Source0 is devices/realme/reatoll/platform/ as a tar of usr (scripts,
# units, drop-ins and configs, MIT-licensed, from postmarketOS). The
# reatoll bring-up modprobe blacklist keeps qrtr_smd (glink smem tx
# crash: alias autoload stays blocked, the boot chain loads it by hand
# once the modem and CDSP are stopped) and the camera stack out of the
# boot until they are fixed.
Name:           luma-reatoll-platform
Version:        0.4.0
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
Requires:       kmod
Requires:       make-dynpart-mappings
Requires:       rmtfs
Requires:       systemd
Requires:       tqftpserv
Requires:       util-linux

%description
Realme 6 Pro platform services on the shared Luma ARM image: the
postmarketOS msm-firmware-loader with the dynamic-partition mappings,
the enablement of rmtfs, tqftpserv and the hexagonrpcd FastRPC
servers for the ADSP, and the SSC sensors boot chain (remoteproc
quiet, qrtr-smd, the hexagonrpc layout, the sensors protection domain
server and the self-healing iio-sensor-proxy). Installed from the
Realme 6 Pro device repository as a client-side layer.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f root/usr/sbin/msm-firmware-loader.sh

%build

%install
cp -a root/. %{buildroot}/
# Enabled by the package itself: a preset applies only on first install,
# and the rmtfs, tqftpserv and hexagonrpcd units come from other
# packages.
install -d %{buildroot}%{_unitdir}/multi-user.target.wants %{buildroot}%{_unitdir}/sysinit.target.wants
for unit in rmtfs tqftpserv hexagonrpcd-adsp-rootpd hexagonrpcd-ssc hexagonrpcd-sdsp msm-firmware-loader-unpack; do
  ln -s ../$unit.service %{buildroot}%{_unitdir}/multi-user.target.wants/$unit.service
done
ln -s ../msm-firmware-loader.service %{buildroot}%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod u+rw,go-w,go+rX {} +

%check
test -x %{buildroot}/usr/sbin/msm-firmware-loader.sh
test ! -e %{buildroot}%{_unitdir}/pd-mapper.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
test -f %{buildroot}%{_unitdir}/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
test -f %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/hexagonrpcd-ssc.service
test ! -e %{buildroot}%{_unitdir}/multi-user.target.wants/pd-mapper.service
test ! -e %{buildroot}%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-sensorspd.service
grep -q 'luma-remoteproc-quiet.sh' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
grep -q 'modprobe qrtr-smd' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
grep -q 'luma-ssc-layout.sh' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
grep -q 'ExecStart=/usr/bin/hexagonrpcd' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
! grep -qE 'Requires=.*\.mount|After=.*\.mount' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
test -x %{buildroot}/usr/sbin/luma-ssc-layout.sh
test -x %{buildroot}/usr/sbin/luma-remoteproc-quiet.sh
test -f %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
grep -q 'Restart=always' %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
grep -q 'ssc-accel' %{buildroot}/usr/lib/udev/rules.d/81-ssc-reattoll-sensors.rules
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/reatoll-gpu-floor.service
test -f %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
test -L %{buildroot}/usr/share/alsa/ucm2/conf.d/sm8250/Realme-reatoll.conf
test "$(cat %{buildroot}/usr/share/device-realme-reatoll/socinfo/hw_platform)" = IDP
test "$(cat %{buildroot}/usr/share/device-realme-reatoll/socinfo/platform_subtype)" = charm
grep -q 'softdep qcom_q6v5_pas pre: oplus_sensor_devinfo' %{buildroot}/usr/lib/modprobe.d/reatoll-sensors.conf
test -f %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf
grep -q 'blacklist qrtr_smd' %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf
grep -q 'TERT_MI2S_RX Audio Mixer MultiMedia1' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
test -x %{buildroot}/usr/sbin/luma-ssc-sensor-ready.sh
grep -q 'b true' %{buildroot}/usr/sbin/luma-ssc-sensor-ready.sh
test -f %{buildroot}%{_unitdir}/luma-ssc-sensor-ready.service
grep -q 'Requires=iio-sensor-proxy.service' %{buildroot}%{_unitdir}/luma-ssc-sensor-ready.service
test -f %{buildroot}%{_unitdir}/gdm.service.d/50-reatoll-sensors.conf
grep -q 'luma-ssc-sensor-ready.service' %{buildroot}%{_unitdir}/gdm.service.d/50-reatoll-sensors.conf
grep -q '0, 0, 1' %{buildroot}/usr/lib/udev/rules.d/81-libssc-realme-reatoll.rules

%files
/usr/sbin/msm-firmware-loader.sh
/usr/sbin/luma-ssc-layout.sh
/usr/sbin/luma-remoteproc-quiet.sh
/usr/sbin/luma-ssc-sensor-ready.sh
%{_unitdir}/luma-ssc-sensor-ready.service
%{_unitdir}/gdm.service.d/50-reatoll-sensors.conf
/usr/bin/msm-firmware-loader-unpack.sh
%{_unitdir}/msm-firmware-loader.service
%{_unitdir}/msm-firmware-loader-unpack.service
%{_unitdir}/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
%{_unitdir}/hexagonrpcd-sdsp.service.d/10-msm-firmware-loader.conf
%{_unitdir}/hexagonrpcd-ssc.service
%{_unitdir}/multi-user.target.wants/rmtfs.service
%{_unitdir}/multi-user.target.wants/tqftpserv.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-rootpd.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-ssc.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-sdsp.service
%{_unitdir}/multi-user.target.wants/msm-firmware-loader-unpack.service
%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
/usr/lib/udev/rules.d/10-fastrpc.rules
%{_unitdir}/reatoll-gpu-floor.service
%{_unitdir}/multi-user.target.wants/reatoll-gpu-floor.service
%{_unitdir}/iio-sensor-proxy.service.d/10-reatoll.conf
%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
/usr/lib/modprobe.d/reatoll-sensors.conf
/usr/lib/modprobe.d/reatoll-bringup.conf
/usr/lib/udev/rules.d/81-libssc-realme-reatoll.rules
/usr/lib/udev/rules.d/81-ssc-reattoll-sensors.rules
/usr/share/alsa/ucm2/Realme/reatoll/reatoll.conf
/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
/usr/share/alsa/ucm2/conf.d/sm8250/Realme-reatoll.conf
/usr/share/device-realme-reatoll/socinfo/hw_platform
/usr/share/device-realme-reatoll/socinfo/platform_subtype
/usr/share/device-realme-reatoll/socinfo/platform_subtype_id
/usr/share/device-realme-reatoll/socinfo/platform_version
/usr/share/device-realme-reatoll/socinfo/revision

%changelog
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.4.0-1.luma.1
- The SSC sensors boot chain, validated on the phone: stop the modem
  and CDSP remoteprocs before qrtr-smd loads (the known glink smem tx
  crash), rebuild the hexagonrpc layout on the tmpfs, run the sensors
  protection domain server from hexagonrpcd and let iio-sensor-proxy
  self-heal behind it (Restart=always); the ssc-accel and ssc-proximity
  udev types; drop pd-mapper (the in-kernel CONFIG_QCOM_PD_MAPPER=y
  protection domain mapper answers servreg-loc, the userspace daemon
  was shipped without its binary) and the sensorspd unit it replaced
  - The correct libssc accelerometer mount matrix (negate X and Y, keep
  Z) and the greeter gate: gdm wants luma-ssc-sensor-ready, so mutter
  computes panel-orientation-managed with the accelerometer already
  discovered and auto-rotation works from the first shell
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
