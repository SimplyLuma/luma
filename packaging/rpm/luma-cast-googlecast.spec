# SPDX-License-Identifier: MPL-2.0
#
# The Google Cast backend for Luma Cast. Built by
# scripts/packages/build-luma-cast-googlecast.sh inside the Fedora 44 builder.
#
# luma-cast-googlecast-sender links Open Screen's libcast and its bundled
# dependencies. It is compiled from Open Screen revision %{openscreen_commit}
# plus src/luma-cast/backends/googlecast/sender/ with Fedora's toolchain (clang,
# lld, compiler-rt, ninja; gn built from the revision Open Screen pins) against
# Open Screen's pinned libc++, on x86_64 and aarch64, by build-sender.sh. Only
# sources are fetched; no prebuilt compiler or sysroot is used. The build records
# the exact revisions and toolchain in openscreen-revisions.txt.

%global openscreen_commit a904f5b8a37bc4c2aa8615e038cab03cc3adc0cf
%global debug_package %{nil}
%global _build_id_links none

Name:           luma-cast-googlecast
Version:        0.1.0
Release:        1.luma.4%{?dist}
Summary:        Google Cast backend for Luma Cast
# Luma code: MPL-2.0. Open Screen: BSD-3-Clause. Bundled in the sender binary:
# abseil (Apache-2.0), BoringSSL (OpenSSL AND SSLeay AND ISC AND MIT AND BSD-3-Clause),
# jsoncpp (MIT), modp_b64 (BSD-3-Clause), perfetto (Apache-2.0 AND BSD-2-Clause AND blessing),
# protobuf (BSD-3-Clause), libc++/libc++abi (Apache-2.0 WITH LLVM-exception).
License:        MPL-2.0 AND BSD-3-Clause AND Apache-2.0 AND MIT AND ISC AND OpenSSL AND SSLeay AND BSD-2-Clause AND blessing AND Apache-2.0 WITH LLVM-exception
URL:            https://projectluma.org/developer/platform/cast
Source0:        luma-cast-googlecast.tar.gz
Source1:        luma-cast-googlecast-sender.tar.gz
ExclusiveArch:  x86_64 aarch64

BuildRequires:  python3-devel
BuildRequires:  python3-gobject
BuildRequires:  systemd-rpm-macros
# The backend is built on the shared helper; %check imports it.
BuildRequires:  luma-cast-backend-common >= 0.1.0-@RELEASE:luma-cast-dlna@
Requires:       luma-cast >= 0.1.0-1.luma.2
Requires:       luma-cast-backend-common >= 0.1.0-@RELEASE:luma-cast-dlna@
Requires:       python3-gobject
Requires:       python3-zeroconf
# The sender is statically linked apart from glibc and libgcc.
Provides:       bundled(openscreen) = 0^20260915git%{sub %{openscreen_commit} 1 8}
Provides:       bundled(abseil-cpp)
Provides:       bundled(boringssl)
Provides:       bundled(jsoncpp)
Provides:       bundled(modp_b64)
Provides:       bundled(perfetto)
Provides:       bundled(protobuf)
Provides:       bundled(libcxx)

%description
Lets Luma Cast show this computer on Chromecasts, Google TVs and TVs with
Google Cast built in. Screens are found with passive mDNS. A cast uses Cast
Streaming, the low-latency mirroring protocol: TLS on port 8009, Cast device
authentication against Google's Cast root certificate and revocation list,
and RTP of the video and sound Luma Cast has already captured and encoded
(H.264 with VA-API, or VP8 in software). Each cast runs in its own sender
process built on Open Screen's libcast.

%prep
%setup -q -c -n %{name}-%{version}
tar -xzf %{SOURCE1}

%build
# The sender binary is built from source by the build script (see header).

%install
install -d %{buildroot}%{_libexecdir}/luma-cast
install -m 0755 luma-cast-googlecast/luma_cast_googlecast.py %{buildroot}%{_libexecdir}/luma-cast/luma-cast-googlecast
install -m 0755 sender/luma-cast-googlecast-sender %{buildroot}%{_libexecdir}/luma-cast/luma-cast-googlecast-sender
install -Dm 0644 luma-cast-googlecast/data/googlecast.backend %{buildroot}%{_datadir}/luma-cast/backends/googlecast.backend
install -Dm 0644 luma-cast-googlecast/data/org.projectluma.Cast1.Backend.GoogleCast.service \
  %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.GoogleCast.service
install -Dm 0644 luma-cast-googlecast/data/luma-cast-backend-googlecast.service \
  %{buildroot}%{_userunitdir}/luma-cast-backend-googlecast.service
# The same process serves luma-nearbyd as a Beam route (docs/beam/routes.md).
install -Dm 0644 luma-cast-googlecast/data/googlecast.route %{buildroot}%{_datadir}/luma-nearbyd/routes/googlecast.route
install -Dm 0644 luma-cast-googlecast/data/org.projectluma.Beam1.Route.googlecast.service \
  %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.googlecast.service
ln -s luma-cast-backend-googlecast.service %{buildroot}%{_userunitdir}/luma-nearby-route-googlecast.service
install -d %{buildroot}%{_licensedir}/%{name}
cp -a sender/licenses/. %{buildroot}%{_licensedir}/%{name}/
install -m 0644 luma-cast-googlecast/LICENSES/MPL-2.0.txt %{buildroot}%{_licensedir}/%{name}/MPL-2.0.txt
install -Dm 0644 sender/openscreen-revisions.txt %{buildroot}%{_docdir}/%{name}/openscreen-revisions.txt

%check
PYTHONPATH=luma-cast-googlecast/tests-support %{python3} -m unittest discover -s luma-cast-googlecast/tests -p "test_*.py" -v
# The sender links only against glibc and libgcc.
! ldd sender/luma-cast-googlecast-sender | grep -vE 'linux-vdso|libpthread|libm\.so|libgcc_s|libc\.so|ld-linux'
sender/luma-cast-googlecast-sender --help 2>&1 | grep -q "usage: luma-cast-googlecast-sender"

%files
%license %{_licensedir}/%{name}
%doc %{_docdir}/%{name}/openscreen-revisions.txt
%{_libexecdir}/luma-cast/luma-cast-googlecast
%{_libexecdir}/luma-cast/luma-cast-googlecast-sender
%{_datadir}/luma-cast/backends/googlecast.backend
%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.GoogleCast.service
%{_userunitdir}/luma-cast-backend-googlecast.service
%{_userunitdir}/luma-nearby-route-googlecast.service
%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.googlecast.service
%dir %{_datadir}/luma-nearbyd
%dir %{_datadir}/luma-nearbyd/routes
%{_datadir}/luma-nearbyd/routes/googlecast.route

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-@RELEASE@
- Probe answers use the Beam route capability keys
- Serve luma-nearbyd as the googlecast Beam route

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- Build the backend on luma-cast-backend-common, the shared helper for Luma Cast
  backends, instead of its own D-Bus plumbing
- Pass the frame socket to the sender correctly and tear the sender down on
  libcast's task runner

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First Google Cast backend: passive discovery, device authentication, Cast
  Streaming mirroring of H.264/VP8 and Opus from the Luma Cast core, heartbeats,
  keyframe and bandwidth feedback, built on Open Screen a904f5b8
