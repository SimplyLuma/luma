# SPDX-License-Identifier: Apache-2.0
# Realme 6 Pro (reatoll) platform services for Luma: the postmarketOS
# msm-firmware-loader (MIT) that mounts the stock firmware partitions
# (including the dynamic vendor partition inside super, mapped by
# make-dynpart-mappings) and points the kernel firmware loader at them,
# the FastRPC udev rule, and the enablement of the Qualcomm remoteproc
# services: rmtfs and tqftpserv (luma-qcom-userspace), pd-mapper and
# hexagonrpcd. Source0 is devices/realme/reatoll/platform/ as a tar of
# usr (scripts, units and drop-ins, MIT-licensed, from postmarketOS).
Name:           luma-reatoll-platform
Version:        0.1.0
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
test -f %{buildroot}%{_unitdir}/system/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf

%files
/usr/sbin/msm-firmware-loader.sh
/usr/bin/msm-firmware-loader-unpack.sh
%{_unitdir}/msm-firmware-loader.service
%{_unitdir}/msm-firmware-loader-unpack.service
%{_unitdir}/pd-mapper.service
%{_unitdir}/system/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
%{_unitdir}/system/hexagonrpcd-adsp-sensorspd.service.d/10-msm-firmware-loader.conf
%{_unitdir}/system/hexagonrpcd-sdsp.service.d/10-msm-firmware-loader.conf
%{_unitdir}/multi-user.target.wants/rmtfs.service
%{_unitdir}/multi-user.target.wants/tqftpserv.service
%{_unitdir}/multi-user.target.wants/pd-mapper.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-rootpd.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-sensorspd.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-sdsp.service
%{_unitdir}/multi-user.target.wants/msm-firmware-loader-unpack.service
%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
%{_unitdir}/udev/rules.d/10-fastrpc.rules

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.1.0-1.luma.1
- msm-firmware-loader, the FastRPC rule and the remoteproc service
  enablement for the reatoll port
