# SPDX-License-Identifier: MPL-2.0
# (This spec file is Luma packaging metadata; the package it builds is GPL-3.0-or-later.)
Name:           luma-cast-miracast
Version:        0.1.0
Release:        1.luma.2%{?dist}
Summary:        Miracast (Wi-Fi Direct) and MS-MICE backend for Luma Cast

# The whole program is GPL-3.0-or-later: it is built on the Wi-Fi Display
# stack of GNOME Network Displays (vendored under gnd/, see gnd/README.md).
# It runs as a separate process and talks to the MPL-2.0 luma-cast core only
# over D-Bus and a frame socket; nothing is linked across that boundary.
License:        GPL-3.0-or-later
URL:            https://projectluma.org
Source0:        %{name}-%{version}.tar.gz

BuildRequires:  gcc
BuildRequires:  meson >= 1.0
BuildRequires:  pkgconfig(glib-2.0) >= 2.74
BuildRequires:  pkgconfig(gio-unix-2.0)
BuildRequires:  pkgconfig(gstreamer-1.0) >= 1.20
BuildRequires:  pkgconfig(gstreamer-app-1.0)
BuildRequires:  pkgconfig(gstreamer-video-1.0)
BuildRequires:  pkgconfig(gstreamer-rtsp-1.0)
BuildRequires:  pkgconfig(gstreamer-rtsp-server-1.0)
BuildRequires:  pkgconfig(libnm) >= 1.16
BuildRequires:  pkgconfig(avahi-client)
BuildRequires:  pkgconfig(avahi-gobject)
BuildRequires:  pkgconfig(json-glib-1.0)
BuildRequires:  systemd-rpm-macros

# Only useful as a luma-cast backend; the core activates it over D-Bus.
# The routes need the core's route `endpoint` key.
Requires:       luma-cast >= 0.1.0-@RELEASE:luma-cast@
# The Beam routes (miracast, ms-mice) are served through the core by luma_cast_backend.coreroute
Requires:       python3
Requires:       python3-gobject-base
Requires:       luma-cast-backend-common >= 0.1.0-@RELEASE:luma-cast-dlna@
Supplements:    luma-cast
Enhances:       luma-cast
# RTSP server, RTP, MPEG-TS muxing and H.264 parsing
Requires:       gstreamer1-rtsp-server%{?_isa}
Requires:       gstreamer1-plugins-good%{?_isa}
Requires:       gstreamer1-plugins-bad-free%{?_isa}
# Wi-Fi Direct goes through NetworkManager; MS-MICE discovery through Avahi
Requires:       NetworkManager-libnm%{?_isa}
Recommends:     NetworkManager-wifi
Recommends:     avahi
# AAC for receiver sound when the core sends PCM. Not on aarch64: Raspberry Pi 5
# replaces bad-free and bad-free-libs with its own build, and Fedora's -extras
# requires the libs of its own release, so a generic ARM image carrying it cannot
# take the Pi override.
%ifnarch aarch64
Recommends:     gstreamer1-plugins-bad-free-extras
%endif
# The pipewire transport encodes here (VA-API, then OpenH264)
Recommends:     gstreamer1-plugin-openh264

%description
luma-cast-miracast lets Luma Cast show a screen on Miracast receivers, both
over Wi-Fi Direct (through NetworkManager) and over the local network with
Microsoft's Miracast over Infrastructure (MS-MICE). It is built on the Wi-Fi
Display stack of GNOME Network Displays and runs as its own process, activated
by the luma-cast service. It also serves luma-nearbyd as the Beam routes
miracast and ms-mice, through the luma-cast core.

%prep
%autosetup -n %{name}-%{version}

%build
%meson -Dsystemd_user_unit_dir=%{_userunitdir} -Dfirewalld_zone_dir=%{_prefix}/lib/firewalld/zones
%meson_build

%install
%meson_install
install -Dpm0644 gnd/README.md %{buildroot}%{_docdir}/%{name}/GND-README.md
install -Dpm0644 gnd/MODIFICATIONS.md %{buildroot}%{_docdir}/%{name}/GND-MODIFICATIONS.md
# Beam routes (docs/beam/routes.md). The backend answers only the luma-cast core,
# so each route is a small process that casts through the core.
for route in miracast ms-mice; do
  cat > %{buildroot}%{_libexecdir}/luma-cast/luma-cast-route-$route <<EOS
#!/usr/bin/python3 -sP
import sys
from luma_cast_backend.coreroute import main
sys.exit(main(backend="miracast", protocol="$route"))
EOS
  chmod 0755 %{buildroot}%{_libexecdir}/luma-cast/luma-cast-route-$route
  install -Dpm0644 data/$route.route %{buildroot}%{_datadir}/luma-nearbyd/routes/$route.route
  install -Dpm0644 data/org.projectluma.Beam1.Route.$route.service \
      %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.$route.service
  install -Dpm0644 data/luma-nearby-route-$route.service \
      %{buildroot}%{_userunitdir}/luma-nearby-route-$route.service
done

%check
%{buildroot}%{_libexecdir}/luma-cast/luma-cast-miracast --version

%files
%license gnd/COPYING
%doc README.md
%{_docdir}/%{name}/GND-README.md
%{_docdir}/%{name}/GND-MODIFICATIONS.md
%dir %{_libexecdir}/luma-cast
%{_libexecdir}/luma-cast/luma-cast-miracast
%dir %{_datadir}/luma-cast
%dir %{_datadir}/luma-cast/backends
%{_datadir}/luma-cast/backends/miracast.backend
%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.Miracast.service
%{_userunitdir}/luma-cast-backend-miracast.service
%{_prefix}/lib/firewalld/zones/Luma-WiFi-Display.xml
%{_libexecdir}/luma-cast/luma-cast-route-miracast
%{_libexecdir}/luma-cast/luma-cast-route-ms-mice
%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.miracast.service
%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.ms-mice.service
%{_userunitdir}/luma-nearby-route-miracast.service
%{_userunitdir}/luma-nearby-route-ms-mice.service
%dir %{_datadir}/luma-nearbyd
%dir %{_datadir}/luma-nearbyd/routes
%{_datadir}/luma-nearbyd/routes/miracast.route
%{_datadir}/luma-nearbyd/routes/ms-mice.route

%changelog
* Mon Nov 30 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-@RELEASE@
- Serve luma-nearbyd as the Beam routes miracast and ms-mice, through the
  luma-cast core (luma_cast_backend.coreroute)

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- aarch64: no gstreamer1-plugins-bad-free-extras recommendation; it conflicts
  with the Raspberry Pi 5 bad-free override

* Tue Sep 15 2026 Project Luma <dev@projectluma.org> - 0.1.0-1.luma.1
- Miracast over Wi-Fi Direct and MS-MICE backend for Luma Cast (ADR-034),
  built on GNOME Network Displays 0.98.0-4-g8c6a4de.
