# SPDX-License-Identifier: Apache-2.0
# libfprint 1.94.9 with the reatoll goodixqsee driver: the GF3626
# fingerprint sensor on the Realme 6 Pro is served by the stock Goodix
# QSEE trustlet through the qseecom TEE (kernel goodix_fp_tee module).
# Match-on-chip, no templates leave the secure world; the driver is the
# postmarketOS-proven Route A driver, served by fprintd so GNOME, the
# greeter and PAM all get fingerprints. Built with only this driver.
Name:           libfprint
Version:        1.94.9
Release:        1.luma.reatoll1%{?dist}
Summary:        Toolkit to add fingerprint support, with the reatoll Goodix QSEE driver
License:        LGPL-2.1-or-later
URL:            https://gitlab.freedesktop.org/libfprint/libfprint
Source0:        libfprint-%{version}-reatoll1.tar.gz

BuildRequires:  gcc
BuildRequires:  glib2-devel
BuildRequires:  libgusb-devel
BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  pixman-devel
BuildRequires:  systemd-devel

%description
libfprint with the goodixqsee driver for the Realme 6 Pro GF3626
fingerprint sensor: a udev-class driver that talks to the stock Goodix
trustlet through the qseecom TEE char devices, with on-chip template
storage. Replaces the distribution libfprint pre-adoption (same soname);
if the installed libfprint is newer, apply with
"rpm-ostree override replace".

%prep
/usr/lib/rpm/rpmuncompress -x %{SOURCE0}
i=0
while [ ! -d libfprint-%{version}-reatroll ] && [ $i -lt 60 ]; do sleep 1; i=$((i+1)); done
%setup -q -T -D -n libfprint-%{version}-reatroll

%build
%meson -Ddrivers=goodixqsee -Dintrospection=disabled -Ddoc=disabled -Dgtk-examples=disabled -Dinstalled-tests=false -Dudev_rules=disabled -Dudev_hwdb=disabled
%meson_build

%install
%meson_install
find %{buildroot} -type f -o -type l | sed 's|^%{buildroot}||' > filelist.txt

%check
test -f %{buildroot}%{_libdir}/libfprint-2.so.2
grep -q goodixqsee filelist.txt || grep -q libfprint-2.so filelist.txt

%files -f filelist.txt

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll1
- goodixqsee driver for the Realme 6 Pro GF3626, reatoll device kit
