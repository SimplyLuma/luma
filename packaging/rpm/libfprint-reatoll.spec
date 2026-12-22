# SPDX-License-Identifier: Apache-2.0
# Official libfprint 1.94.9 plus the committed reatoll goodixqsee text
# patch. The GF3626 fingerprint sensor on the Realme 6 Pro is served by
# the stock Goodix QSEE trustlet through the qseecom TEE (kernel
# goodix_fp_tee module). Match-on-chip: no templates leave the secure
# world. The driver originates from the realme-6-pro-nura R4 tree; it is
# not a postmarketOS driver. Build only this driver.
Name:           libfprint-reatoll
Version:        1.94.9
Release:        1.luma.reatoll3%{?dist}
Summary:        Toolkit to add fingerprint support, with the reatoll Goodix QSEE driver
License:        LGPL-2.1-or-later
URL:            https://gitlab.freedesktop.org/libfprint/libfprint
Source0:        https://gitlab.freedesktop.org/libfprint/libfprint/-/archive/v%{version}/libfprint-v%{version}.tar.gz
Source1:        libfprint-reatoll-1.94.9-changed-files.sha256
Patch0:         0001-goodixqsee-driver.patch

BuildRequires:  gcc
BuildRequires:  glib2-devel
BuildRequires:  libgusb-devel
BuildRequires:  libgudev-devel
BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  pixman-devel
BuildRequires:  systemd-devel

%description
Official libfprint with the goodixqsee driver for the Realme 6 Pro
GF3626 fingerprint sensor: a udev-class driver that talks to the stock
Goodix trustlet through the qseecom TEE char devices, with on-chip
template storage. Replaces the distribution libfprint pre-adoption
(same soname); if the installed libfprint is newer, apply with
"rpm-ostree override replace".

%prep
%setup -q -n libfprint-v%{version}
%patch -P 0 -p1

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
# Pin every file changed by the text patch against the reviewed manifest.
sha256sum --check --strict --quiet %{SOURCE1}
test -f %{buildroot}%{_libdir}/libfprint-2.so.2
strings %{buildroot}%{_libdir}/libfprint-2.so.2 > libfprint-reatoll.strings
grep -q goodixqsee libfprint-reatoll.strings

%files -f filelist.txt

%changelog
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll3
- Publish the reproducible source recipe: official v1.94.9 archive,
  committed goodixqsee text patch and an 11-file post-patch SHA-256
  manifest. Correct the provenance: the driver comes from the
  realme-6-pro-nura R4 tree, not postmarketOS. No binary payload is
  committed and binary identity with a different build host is not claimed.

* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll2
- reatoll2: nura r4 driver state (goodixqsee.c 3bd0765b, transport v53 close-session
  fix, embedded supplicant map_path v3.1); %check now hard-requires goodixqsee

* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll1
- goodixqsee driver for the Realme 6 Pro GF3626, reatoll device kit
