%global _lto_cflags -flto=2 -ffat-lto-objects
%global build_cflags %{build_cflags} -DLUMA_NATIVE_ESIM_PRODUCTION_OWNER
# SPDX-License-Identifier: Apache-2.0
Name:           luma-esim-broker
Version:        0.1.0
Release:        17.luma3%{?dist}
Summary:        Native eSIM profile management for Luma Settings
License:        Apache-2.0 AND GPL-2.0-or-later
Source0:        luma-esim-broker-%{version}.tar.gz
ExclusiveArch:  x86_64 aarch64
BuildRequires:  gcc
BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  pkgconfig(gio-unix-2.0) >= 2.80
BuildRequires:  pkgconfig(json-glib-1.0) >= 1.8
BuildRequires:  dbus-daemon
BuildRequires:  systemd-rpm-macros
Requires:       polkit
Requires:       luma-lpac >= 2.3.0-4
%{?systemd_requires}

%description
Native eSIM profile-management service for Luma Settings. The broker coordinates
modem-owned profile transport with IMS reservations and current SIM-slot and
operation-epoch evidence, using the maintained LPAC provider.

%prep
%autosetup -n luma-esim-broker-%{version}

%build
%meson
%meson_build

%install
%meson_install

%check
%ninja_build -C %{_vpath_builddir} meson-test-prereq
G_DEBUG=fatal-warnings %meson_test --no-rebuild

%post
%systemd_post luma-esim.service

%preun
%systemd_preun luma-esim.service

%postun
%systemd_postun_with_restart luma-esim.service

%files
%license LICENSE.md
%doc README.md
%{_libexecdir}/luma-esim-service
%{_libexecdir}/luma-esim-sit-relay
%{_datadir}/luma-esim/org.projectluma.ESim1.xml
%{_datadir}/polkit-1/actions/org.projectluma.esim.policy
%{_datadir}/dbus-1/system.d/org.projectluma.ESim1.conf
%{_datadir}/dbus-1/system-services/org.projectluma.ESim1.service
%{_unitdir}/luma-esim.service

%changelog
* Thu Dec 31 2026 Project Luma - 0.1.0-17.luma3
- Tell a refused code, a missing or wrong confirmation code and an unknown
  server apart, and pass a confirmation code on.

* Thu Dec 31 2026 Project Luma - 0.1.0-17.luma2
- Load plans of more than 58 KB, and give a download 15 minutes.

* Thu Dec 24 2026 Project Luma - 0.1.0-@RELEASE@
- Reach the eUICC behind a SIT (Exynos) modem through sit-proxy whenever it is
  listening, and start the device's card-reload unit after a switch.
- Take the Titan 2 Elite's changes 8 to 15: its modem transport, queued carrier
  notifications after a change, and cancelled polkit questions.
- Use luma-lpac, which checks the profile server's certificate.

* Mon Nov 09 2026 Project Luma - 16.luma1
- Source moved to SimplyLuma/luma (7.luma1 source). The luma_esim policy
  module is part of the OS image policy; the package no longer runs semodule
  (inside an rpm-ostree layering transaction it left the new deployment's
  /usr mislabelled). luma-esim.service starts only when the module is in the
  active policy. License names the GPL-2.0-or-later ModemManager code.
* Fri Oct 16 2026 Project Luma - 7.luma1
- Report org.projectluma.ESim1.NotReady while phone ownership is not yet
  available, so clients wait instead of showing a failure.
* Thu Oct 15 2026 Project Luma - 6.luma1
- Ship an SELinux module so dbus-broker can pass ModemManager's eSIM
  transport; without it ModemManager lost its bus name and exited.
* Tue Oct 13 2026 Project Luma - 5.luma1
- Preserve native reservation ownership and bounded terminal release.
- Add optional non-authoritative display suffix with privacy controls.
* Mon Oct 12 2026 Project Luma - 3.luma1
- Integrate the qualified native normal profile-management source cohort.
* Fri Oct 09 2026 Luma Engineering <engineering@projectluma.org> - 0.1.0-1.experimental
- Package the shared native eSIM Settings broker and private-bus checks
