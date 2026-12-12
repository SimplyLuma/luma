# SPDX-License-Identifier: Apache-2.0
# libfprint 1.94.9 with the reatoll goodixqsee driver: the GF3626
# fingerprint sensor on the Realme 6 Pro is served by the stock Goodix
# QSEE trustlet through the qseecom TEE (kernel goodix_fp_tee module).
# Match-on-chip, no templates leave the secure world; the driver is the
# postmarketOS-proven Route A driver, served by fprintd so GNOME, the
# greeter and PAM all get fingerprints. Built with only this driver.
Name: libfprint-reatoll
Version:        1.94.9
Release:        1.luma.reatoll2%{?dist}
Summary:        Toolkit to add fingerprint support, with the reatoll Goodix QSEE driver
License:        LGPL-2.1-or-later
URL:            https://gitlab.freedesktop.org/libfprint/libfprint
Source0:        libfprint-%{version}-reatoll2-src.tar

BuildRequires:  gcc
BuildRequires:  glib2-devel
BuildRequires:  libgusb-devel
BuildRequires:  libgudev-devel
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
tar -xf %{SOURCE0}
%setup -q -T -D -n libfprint-%{version}-reatoll

%build
%meson -Ddrivers=goodixqsee -Dintrospection=false -Ddoc=false -Dgtk-examples=false -Dinstalled-tests=false -Dudev_rules=disabled -Dudev_hwdb=disabled
%meson_build

%install
%meson_install
rm -rf %{buildroot}/usr/include/libfprint-2 %{buildroot}/usr/lib64/pkgconfig
find %{buildroot} -type f -o -type l | sed 's|^%{buildroot}||' > filelist.txt
# Runtime-only package (override-replace target, reatoll1.2 precedent):
# no pkgconfig file, no headers, so rpm generates no pkgconfig() requires
# the runtime image cannot satisfy.
grep -v -e '/pkgconfig/' -e '/usr/include/' filelist.txt > filelist.tmp && mv filelist.tmp filelist.txt

%check
test -f %{buildroot}%{_libdir}/libfprint-2.so.2
strings %{buildroot}%{_libdir}/libfprint-2.so.2 | grep -q goodixqsee

%files -f filelist.txt

%changelog
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll2
- reatoll2: nura r4 driver state (goodixqsee.c 3bd0765b, transport v53 close-session
  fix, embedded supplicant map_path v3.1); %check now hard-requires goodixqsee

* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll1
- goodixqsee driver for the Realme 6 Pro GF3626, reatoll device kit
