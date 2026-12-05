# SPDX-License-Identifier: Apache-2.0
# pd-mapper from linux-msm, built for the reatoll device repository: the
# Qualcomm protection domain mapper service remoteproc needs. The unit is
# the postmarketOS one (MIT).
%global debug_package %{nil}

Name:           pd-mapper
Version:        0
Release:        0.1.20261126git34ae957%{?dist}
Summary:        Qualcomm protection domain mapper service
License:        BSD-3-Clause
URL:            https://github.com/linux-msm/pd-mapper
Source0:        pd-mapper.tar
Source1:        pd-mapper.service
BuildRequires:  gcc
BuildRequires:  make
BuildRequires:  pkgconfig(qrtr)
BuildRequires:  pkgconfig(liblzma)
BuildRequires:  systemd-rpm-macros

%description
Qualcomm protection domain mapper service: registers the protection
domains of the remote processors so the modem and DSP services can be
routed.

%prep
%setup -q -n pd-mapper

%build
%make_build CFLAGS="%{build_cflags}" LDFLAGS="%{build_ldflags} -lqrtr -llzma"

%install
install -D -m 0755 pd-mapper %{buildroot}/usr/bin/pd-mapper
install -D -m 0644 %{SOURCE1} %{buildroot}%{_unitdir}/pd-mapper.service

%post
%systemd_post pd-mapper.service

%preun
%systemd_preun pd-mapper.service

%files
/usr/bin/pd-mapper
%{_unitdir}/pd-mapper.service

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0-0.1.20261126git34ae957
- Built from linux-msm/pd-mapper git 34ae957 for the reatoll device repository
