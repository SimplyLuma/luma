# SPDX-License-Identifier: Apache-2.0
# iio-sensor-proxy rebuilt with Qualcomm SSC support for the reatoll
# device kit: the Fedora build leaves -Dssc-support disabled because
# libssc is not packaged there, and without it no ADSP sensor reaches
# the desktop (no auto-rotation, no ambient light).
Name:           iio-sensor-proxy
Version:        3.9
Release:        1.luma.reatoll1%{?dist}
Summary:        IIO sensors to D-Bus proxy, with Qualcomm SSC support
License:        GPL-2.0-or-later
URL:            https://gitlab.freedesktop.org/hadess/iio-sensor-proxy
Source0:        %{name}-%{version}.tar.gz

BuildRequires:  gcc
BuildRequires:  glib2-devel
BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  pkgconfig(libssc)
BuildRequires:  systemd-devel

Requires:       glib2
Requires:       libssc
Requires:       libqmi
Requires:       protobuf-c

%description
iio-sensor-proxy reads the device sensors (accelerometer, light,
proximity...) and exposes them over D-Bus to the desktop. This build
enables the Qualcomm Sensor Core backend so the reatoll ADSP sensors
reach the Luma shell.

%prep
%setup -q -n %{name}-%{version}

%build
%meson -Dssc-support=enabled -Dtests=false -Dgtk-tests=false -Dgtk_doc=false
%meson_build

%install
%meson_install
find %{buildroot} -type f -o -type l | sed 's|^%{buildroot}||' > filelist.txt

%check
test -x %{buildroot}%{_libexecdir}/iio-sensor-proxy
grep -q iio-sensor-proxy.service filelist.txt

%files -f filelist.txt

%changelog
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 3.9-1.luma.reatoll1
- Rebuilt with -Dssc-support=enabled for the reatoll device kit
