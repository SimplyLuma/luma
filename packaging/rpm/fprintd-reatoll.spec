# SPDX-License-Identifier: Apache-2.0
# Official fprintd 1.94.4, built for the reatoll device kit for use at
# runtime with the reatoll libfprint goodixqsee driver. The D-Bus service is
# what GNOME, the greeter and PAM talk to for fingerprint
# enrollment/authentication.
# Provenance note: the archived phone 1.2 RPM had base name "fprintd"
# in its header although its payload was identical to the reatoll1 package
# and its embedded metadata still said fprintd-reatoll/reatoll1. This
# recipe intentionally keeps the reviewed package name fprintd-reatoll;
# it does not claim byte identity with that differently-built phone RPM.
%global use_source_date_epoch_as_buildtime 1
Name:           fprintd-reatoll
Version:        1.94.4
Release:        1.luma.reatoll1.2%{?dist}
Summary:        D-Bus service for fingerprint reader access, reatoll build
License:        GPL-2.0-or-later
URL:            https://gitlab.freedesktop.org/libfprint/fprintd
Source0:        https://gitlab.freedesktop.org/libfprint/fprintd/-/archive/v%{version}/fprintd-v%{version}.tar.gz

BuildRequires:  dbus-devel
BuildRequires:  gcc
BuildRequires:  glib2-devel
BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  pam-devel
BuildRequires:  pkgconfig(libfprint-2)
BuildRequires:  polkit-devel
BuildRequires:  systemd-devel

Requires:       libfprint >= 1.94.9
Requires:       polkit
Requires:       systemd

%description
Official fprintd, the fingerprint D-Bus service, built for the reatoll
device kit for use with the libfprint goodixqsee driver at runtime. If the
installed fprintd is newer, apply with "rpm-ostree override replace".

%prep
%setup -q -n fprintd-v%{version}

%build
%meson -Dman=false -Dgtk_doc=false -Dpam=true -Dsystemd=true
%meson_build

%install
%meson_install
find %{buildroot} -type f -o -type l | sed 's|^%{buildroot}||' > filelist.txt

%check
grep -q fprintd.service filelist.txt
grep -q pam_fprintd.so filelist.txt
test -f %{buildroot}%{_unitdir}/fprintd.service

%files -f filelist.txt

%changelog
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.4-1.luma.reatoll1.2
- Publish the official v1.94.4 source recipe and document the archived
  phone RPM header/name anomaly. The clean build is verified by its
  payload checks; byte identity with the old build host is not claimed.

* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.4-1.luma.reatoll1
- Built into the reatoll device kit against the goodixqsee libfprint
