%global commit 3ff35594ec15062a3ed10c3da1c26eb0a13390b8
%global debug_package %{nil}

Name:           luma-lpac
Version:        2.3.0
Release:        1.luma1%{?dist}
Summary:        Local profile agent for luma-esim-broker
License:        AGPL-3.0-only AND LGPL-2.1-only AND MIT AND CC0-1.0
URL:            https://github.com/estkme-group/lpac
Source0:        lpac-%{commit}.tar.gz
Source1:        luma_mm_fd.c
Source2:        luma-owned-apdu-wire.h
Source3:        test-lpac-owned-fd.py
Patch0:         0001-profile-download-read-activation-code-from-stdin.patch
Patch1:         0002-profile-enable-read-identifier-from-stdin.patch
Patch2:         0003-profile-enable-accept-19-digit-iccid.patch
Patch3:         0004-profile-management-protected-selectors.patch
Patch4:         0005-luma-owned-fd-driver.patch

ExclusiveArch:  x86_64 aarch64
BuildRequires:  cmake >= 3.23
BuildRequires:  cjson-devel
BuildRequires:  gcc
BuildRequires:  libcurl-devel
BuildRequires:  make
BuildRequires:  pkgconfig
BuildRequires:  python3

Provides:       lpac = %{version}-%{release}
Provides:       luma-lpac-protected-profile-selectors = 1
Provides:       luma-lpac-owned-mm-fd = 1
Conflicts:      lpac
Conflicts:      lpac-fp6
Conflicts:      lpac-titan2e

%description
lpac with the APDU channel luma-esim-broker hands it as an inherited socket,
and HTTPS. It opens no modem device itself. Activation codes and profile
selectors are read from standard input, never from arguments.

%prep
%autosetup -n lpac-%{commit} -p1
install -m 0644 %{SOURCE1} %{SOURCE2} driver/apdu/

%build
%cmake \
  -DUSE_SYSTEM_DEPS=ON \
  -DLPAC_DYNAMIC_LIBEUICC=ON \
  -DLPAC_WITH_APDU_LUMA_MM_FD=ON \
  -DLPAC_WITH_APDU_PCSC=OFF \
  -DLPAC_WITH_APDU_AT=OFF \
  -DLPAC_WITH_APDU_GBINDER=OFF \
  -DLPAC_WITH_APDU_QMI=OFF \
  -DLPAC_WITH_APDU_QMI_QRTR=OFF \
  -DLPAC_WITH_APDU_UQMI=OFF \
  -DLPAC_WITH_APDU_MBIM=OFF \
  -DLPAC_WITH_HTTP_CURL=ON \
  -DLPAC_WITH_HTTP_WINHTTP=OFF
%cmake_build

%install
%cmake_install
rm -rf %{buildroot}%{_includedir} %{buildroot}%{_libdir}/pkgconfig
rm -f %{buildroot}%{_libdir}/libeuicc.so \
  %{buildroot}%{_libdir}/libeuicc-driver-loader.so \
  %{buildroot}%{_libdir}/libeuicc-drivers.so

%check
# lpac finds its drivers through its RPATH, so run the build tree's.
%{_vpath_builddir}/src/lpac version | grep -F '"2.3.0"' >/dev/null
python3 %{SOURCE3} %{_vpath_builddir}/src/lpac

%files
%license LICENSES REUSE.toml
%doc README.md docs/ENVVARS.md docs/USAGE.md
%{_bindir}/lpac
%{_libdir}/libeuicc.so.*
%{_libdir}/libeuicc-driver-loader.so.*
%{_libdir}/libeuicc-drivers.so.*
%{_libdir}/liblpac-utils.so
%dir %{_libdir}/lpac
%dir %{_libdir}/lpac/driver
%{_libdir}/lpac/driver/driver_apdu_luma_mm_fd.so
%{_libdir}/lpac/driver/driver_apdu_stdio.so
%{_libdir}/lpac/driver/driver_http_curl.so
%{_libdir}/lpac/driver/driver_http_stdio.so

%changelog
* Thu Dec 24 2026 Project Luma - 2.3.0-1.luma1
- The lpac luma-esim-broker requires, for every phone.
