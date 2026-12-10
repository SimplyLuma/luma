# SPDX-License-Identifier: GPL-3.0-or-later
# libssc, DylanVanAssche's library for the Qualcomm Sensor Core sensors
# (https://codeberg.org/DylanVanAssche/libssc, GPL-3.0-or-later). iio-sensor-proxy
# links it for the ssc-light, ssc-compass, ssc-accel and ssc-proximity drivers.
# Fedora does not package it. Built by scripts/packages/build-iio-sensor-proxy.sh
# from the tarball pinned in config/desktop/inputs.env.

Name:           libssc
Version:        0.4.4
Release:        1.luma.1%{?dist}
Summary:        Library to expose Qualcomm Sensor Core sensors
License:        GPL-3.0-or-later
URL:            https://codeberg.org/DylanVanAssche/libssc
Source0:        %{url}/archive/v%{version}.tar.gz#/%{name}-%{version}.tar.gz

BuildRequires:  gcc
BuildRequires:  meson >= 1.4.0
BuildRequires:  protobuf-compiler
BuildRequires:  protobuf-c-devel
BuildRequires:  pkgconfig(glib-2.0) >= 2.56
BuildRequires:  pkgconfig(gio-unix-2.0)
BuildRequires:  pkgconfig(qmi-glib) >= 1.33.4
# Meson configures the mock SSC server (tests) and needs these even though
# the suite skips its cases in the build container (no QRTR/D-Bus there).
BuildRequires:  python3-devel
BuildRequires:  python3-gobject-base
BuildRequires:  python3-protobuf
BuildRequires:  qrtr-devel

%description
libssc exposes the sensors managed by the Qualcomm Sensor Core (accelerometer,
light, proximity, compass) as a GLib library. It reaches the ADSP over QRTR.
Services using it must allow the AF_QIPCRTR address family.

%package devel
Summary:        Development files for %{name}
Requires:       %{name}%{?_isa} = %{version}-%{release}

%description devel
Headers and pkg-config file for building against libssc.

%prep
%autosetup -n %{name}

%build
%meson
%meson_build

%install
%meson_install
# Mock SSC server used only by the test suite.
rm -r %{buildroot}%{_prefix}/lib/python3*/site-packages/ssc_server %{buildroot}%{_libexecdir}/installed-tests

%check
%meson_test
# The suite skips every test without an SSC server; these checks can fail.
test -x %{buildroot}%{_bindir}/ssccli
readelf -V %{buildroot}%{_libdir}/libssc.so.2 | grep -q LIBSSC_0.4.0

%files
%license LICENSE
%doc README.md CHANGELOG.md
%{_libdir}/libssc.so.*
%{_bindir}/ssccli

%files devel
%{_includedir}/libssc/
%{_libdir}/libssc.so
%{_libdir}/pkgconfig/libssc.pc

%changelog
* Mon Nov 16 2026 Project Luma <noreply@projectluma.org> - 0.4.4-1.luma.1
- Package libssc 0.4.4 for iio-sensor-proxy's Qualcomm SSC drivers
