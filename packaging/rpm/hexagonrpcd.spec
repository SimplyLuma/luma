# SPDX-License-Identifier: Apache-2.0
# hexagonrpcd from linux-msm, built for the reatoll device repository: the
# FastRPC server for the ADSP root and sensor protection domains. The units
# and the udev rule are the postmarketOS ones (MIT); the fastrpc user comes
# from the sysusers file. Built from git 598b591 plus the linux-msm/hexagonrpc
# pull request #27 stack (Fady): the hexagonfs write paths, the apps_std file
# API, the listener fixes for long input buffers, the sensors registry parent
# directory mapping and the descriptor lifetime fixes the sensors protection
# domain needs to read and write the SSC registry.
%global debug_package %{nil}

Name:           hexagonrpcd
Version:        0
Release:        0.1.20261206git598b591%{?dist}
Summary:        FastRPC server for Qualcomm Hexagon remote processors
License:        MIT
URL:            https://github.com/linux-msm/hexagonrpc
Source0:        hexagonrpc.tar
Source1:        hexagonrpcd-adsp-rootpd.service
Source2:        hexagonrpcd-adsp-sensorspd.service
Source3:        hexagonrpcd-sdsp.service
Source4:        10-fastrpc.rules
Source5:        hexagonrpcd.conf
Patch1:         0001-hexagonfs-add-create-write-truncate-unlink-and-renam.patch
Patch2:         0002-apps_std-serve-fopen-fwrite-fsync-fremove-ftrunc-and.patch
Patch3:         0003-listener-answer-unsupported-requests-and-fetch-input.patch
Patch4:         0004-rpcd_builder-map-the-registry-s-parent-directory-whe.patch
Patch5:         0005-hexagonrpcd-fix-descriptor-lifetimes-and-the-write-p.patch
BuildRequires:  gcc
BuildRequires:  meson
BuildRequires:  pkgconfig(qrtr)
BuildRequires:  systemd-rpm-macros

%description
Server for FastRPC remote procedure calls from the Qualcomm ADSP and SDSP:
serves the root and sensor protection domains of the audio and sensor
subsystems.

%prep
%setup -q -n hexagonrpc
%patch -P 1 -p1
%patch -P 2 -p1
%patch -P 3 -p1
%patch -P 4 -p1
%patch -P 5 -p1

%build
%meson
%meson_build

%install
%meson_install
rm -rf %{buildroot}/usr/lib64/systemd
install -d %{buildroot}%{_unitdir}
install -m 0644 %{SOURCE1} %{SOURCE2} %{SOURCE3} %{buildroot}%{_unitdir}/
install -D -m 0644 %{SOURCE4} %{buildroot}%{_unitdir}/udev/rules.d/10-fastrpc.rules
install -D -m 0644 %{SOURCE5} %{buildroot}%{_sysconfdir}/sysusers.d/hexagonrpcd.conf

%files
/usr/bin/hexagonrpcd
/usr/lib64/libhexagonrpc.so*
/usr/libexec/hexagonrpc/
%{_mandir}/man1/hexagonrpcd.1*
%{_unitdir}/hexagonrpcd-adsp-rootpd.service
%{_unitdir}/hexagonrpcd-adsp-sensorspd.service
%{_unitdir}/hexagonrpcd-sdsp.service
%{_unitdir}/udev/rules.d/10-fastrpc.rules
%{_sysconfdir}/sysusers.d/hexagonrpcd.conf

%changelog
* Sat Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0-0.1.20261206git598b591
- Rebuilt from git 598b591 plus the hexagonrpc pull request #27 stack
  (hexagonfs write paths, apps_std file API, listener long-input fix,
  sensors registry parent mapping, descriptor lifetime fixes): the
  3702396 build could not read or write the SSC sensors registry and
  crash-looped the sensors protection domain
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0-0.1.20261122git3702396
- Built from linux-msm/hexagonrpc git 3702396 for the reatoll device repository
