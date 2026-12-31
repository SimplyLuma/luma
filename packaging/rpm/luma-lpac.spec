%global commit 3ff35594ec15062a3ed10c3da1c26eb0a13390b8
%global debug_package %{nil}
# Private to luma-esim-broker: a phone may also carry another lpac (the
# Titan 2 Elite's lpac-titan2e owns /usr/bin/lpac).
%global private %{_libexecdir}/luma-lpac
%global __provides_exclude_from ^%{private}/.*$
%global __requires_exclude ^lib(euicc|lpac).*\\.so.*$

Name:           luma-lpac
Version:        2.3.0
Release:        4.luma1%{?dist}
Summary:        Local profile agent for luma-esim-broker
License:        AGPL-3.0-only AND LGPL-2.1-only AND MIT AND CC0-1.0
URL:            https://github.com/estkme-group/lpac
Source0:        lpac-%{commit}.tar.gz
Source1:        luma_mm_fd.c
Source2:        luma-owned-apdu-wire.h
Source3:        test-lpac-owned-fd.py
Source4:        gsma-rsp2-root-ci1.pem
Source5:        test-lpac-tls.py
Patch0:         0001-profile-download-read-activation-code-from-stdin.patch
Patch1:         0002-profile-enable-read-identifier-from-stdin.patch
Patch2:         0003-profile-enable-accept-19-digit-iccid.patch
Patch3:         0004-profile-management-protected-selectors.patch
Patch4:         0005-luma-owned-fd-driver.patch
Patch5:         0006-http-curl-verify-the-gsma-root.patch
Patch6:         0007-profile-download-confirmation-code-and-reasons.patch

ExclusiveArch:  x86_64 aarch64
BuildRequires:  cmake >= 3.23
BuildRequires:  cjson-devel
BuildRequires:  gcc
BuildRequires:  libcurl-devel
BuildRequires:  make
BuildRequires:  openssl
BuildRequires:  pkgconfig
BuildRequires:  python3

Provides:       luma-lpac-protected-profile-selectors = 1
Provides:       luma-lpac-owned-mm-fd = 1

%description
lpac with the APDU channel luma-esim-broker hands it as an inherited socket,
and HTTPS. It opens no modem device itself. Activation codes and profile
selectors are read from standard input, never from arguments. Profile servers
must present a certificate chain to the GSMA root in gsma-rsp2-root-ci1.pem.

%prep
%autosetup -n lpac-%{commit} -p1
install -m 0644 %{SOURCE1} %{SOURCE2} driver/apdu/

%build
%cmake \
  -DCMAKE_INSTALL_PREFIX=%{private} \
  -DCMAKE_INSTALL_BINDIR=%{private} \
  -DCMAKE_INSTALL_LIBDIR=lib \
  -DCMAKE_INSTALL_RPATH="%{private}/lib/lpac;%{private}/lib" \
  -DDRIVER_INSTALL_PATH=%{private}/lib/lpac/driver \
  -DCMAKE_C_FLAGS="$CFLAGS -DLPAC_HTTP_CAINFO='\"%{private}/gsma-rsp2-root-ci1.pem\"'" \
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
install -m 0644 %{SOURCE4} %{buildroot}%{private}/
rm -rf %{buildroot}%{private}/include %{buildroot}%{private}/lib/pkgconfig
rm -f %{buildroot}%{private}/lib/lib{euicc,euicc-driver-loader,euicc-drivers}.so

%check
# lpac finds its drivers through its RPATH, so run the build tree's.
# Installed, that is the first RPATH entry plus /driver.
test -e %{buildroot}%{private}/lib/lpac/driver/driver_apdu_luma_mm_fd.so
test -e %{buildroot}%{private}/lib/lpac/driver/driver_http_curl.so
%{_vpath_builddir}/src/lpac version | grep -F '"2.3.0"' >/dev/null
python3 %{SOURCE3} %{_vpath_builddir}/src/lpac
python3 %{SOURCE5} . "$(find %{_vpath_builddir} -name driver_http_curl.so)" %{SOURCE4}

%files
%license LICENSES REUSE.toml
%doc README.md docs/ENVVARS.md docs/USAGE.md
%{private}/

%changelog
* Thu Dec 31 2026 Project Luma - 2.3.0-4.luma1
- Take a confirmation code from standard input.
- Report the server's status codes, and postpone instead of rejecting a
  download that failed, so its code stays valid.

* Thu Dec 31 2026 Project Luma - 2.3.0-3.luma1
- Load plans of more than 58 KB, and allow 15 minutes for one.

* Thu Dec 24 2026 Project Luma - 2.3.0-2.luma1
- Check the profile server's certificate against the GSMA root.
- Install privately for luma-esim-broker, beside any other lpac.

* Thu Dec 24 2026 Project Luma - 2.3.0-1.luma1
- The lpac luma-esim-broker requires, for every phone.
