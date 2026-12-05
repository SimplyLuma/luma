# SPDX-License-Identifier: Apache-2.0
# fprintd built into the reatoll device kit against our libfprint with
# the goodixqsee driver: the D-Bus service GNOME, the greeter and PAM
# all talk to for fingerprint enrollment and authentication.
Name:           fprintd
Version:        1.94.4
Release:        1.luma.reatoll1%{?dist}
Summary:        D-Bus service for fingerprint reader access, reatoll build
License:        GPL-2.0-or-later
URL:            https://gitlab.freedesktop.org/libfprint/fprintd
Source0:        %{name}-%{version}-src.tar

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
fprintd, the fingerprint D-Bus service, built for the reatoll device
kit against the libfprint goodixqsee driver. If the installed fprintd
is newer, apply with "rpm-ostree override replace".

%prep
tar -xf %{SOURCE0}
i=0
while [ ! -d fprintd-v%{version} ] && [ $i -lt 60 ]; do sleep 1; i=$((i+1)); done
%setup -q -T -D -n fprintd-v%{version}

%build
%meson -Dman=false -Dgtk_doc=false -Dpam=true -Dsystemd=true
%meson_build

%install
%meson_install
find %{buildroot} -type f -o -type l | sed 's|^%{buildroot}||' > filelist.txt

%check
grep -q fprintd.service filelist.txt
grep -q pam_fprintd.so filelist.txt

%files -f filelist.txt

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.4-1.luma.reatoll1
- Built into the reatoll device kit against the goodixqsee libfprint
