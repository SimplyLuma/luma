# SPDX-License-Identifier: MPL-2.0
%global backenddir %{_prefix}/lib/luma-cast/backends/airplay

Name:           luma-cast-airplay
Version:        0.1.0
Release:        1.luma.2%{?dist}
Summary:        AirPlay sender backend for Luma Cast and Beam

# Luma-original code is MPL-2.0 (an OS product service). pyatv (MIT) is a
# separate, unmodified runtime dependency; nothing third-party or Apple-derived
# is shipped in this package (NOTICE.md).
License:        MPL-2.0
URL:            https://projectluma.org
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  python3-pytest
BuildRequires:  python3-gobject-base
BuildRequires:  python3-cryptography
BuildRequires:  python3-zeroconf
BuildRequires:  python3-pyatv
BuildRequires:  luma-cast-backend-common >= 0.1.0-@RELEASE:luma-cast-dlna@
BuildRequires:  systemd-rpm-macros

Requires:       luma-cast
Supplements:    luma-cast
Enhances:       luma-cast
Requires:       python3
Requires:       python3-gobject-base
# Media, audio and pairing (HAP PIN, transient) run on pyatv.
Requires:       python3-pyatv
Requires:       python3-cryptography
Requires:       python3-zeroconf
Requires:       luma-cast-backend-common >= 0.1.0-@RELEASE:luma-cast-dlna@
# Keyring for HomeKit credentials.
Recommends:     python3-secretstorage

%description
The AirPlay sender backend for Luma Cast and Beam. It discovers Apple TV and
AirPlay 2 receivers, pairs (transient, or the PIN the receiver shows), plays
media URLs with /play and audio with AirPlay 2, and probes receivers with
GET /info. It serves luma-cast and luma-nearbyd (the airplay Beam route).
Showing the screen is gated and off; there is no FairPlay or Apple-derived
material.

%prep
%autosetup -n %{name}-%{version}

%build
# Pure Python.

%install
install -d %{buildroot}%{backenddir}/tools
cp -r airplay/luma_cast_airplay %{buildroot}%{backenddir}/
install -m0755 airplay/tools/airplay_probe.py %{buildroot}%{backenddir}/tools/
install -d %{buildroot}%{_libexecdir}/luma-cast
cat > %{buildroot}%{_libexecdir}/luma-cast/luma-cast-airplay <<'EOF'
#!/usr/bin/python3 -sP
import sys
sys.path.insert(0, "%{backenddir}")
from luma_cast_airplay.__main__ import main
sys.exit(main())
EOF
chmod 0755 %{buildroot}%{_libexecdir}/luma-cast/luma-cast-airplay
install -Dpm0644 airplay/data/org.projectluma.Cast1.Backend1.AirPlay.xml \
    %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.Cast1.Backend1.AirPlay.xml
install -Dpm0644 airplay/data/airplay.backend %{buildroot}%{_datadir}/luma-cast/backends/airplay.backend
install -Dpm0644 airplay/data/org.projectluma.Cast1.Backend.AirPlay.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.AirPlay.service
install -Dpm0644 airplay/data/luma-cast-backend-airplay.service \
    %{buildroot}%{_userunitdir}/luma-cast-backend-airplay.service
# The same process serves luma-nearbyd as a Beam route (docs/beam/routes.md).
install -Dpm0644 airplay/data/airplay.route %{buildroot}%{_datadir}/luma-nearbyd/routes/airplay.route
install -Dpm0644 airplay/data/org.projectluma.Beam1.Route.airplay.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.airplay.service
ln -s luma-cast-backend-airplay.service %{buildroot}%{_userunitdir}/luma-nearby-route-airplay.service
%py_byte_compile %{python3} %{buildroot}%{backenddir}

%check
cd airplay
PYTHONPATH=%{buildroot}%{backenddir} %{python3} -m pytest -q -p no:cacheprovider tests

%files
%license LICENSES/MPL-2.0.txt
%doc airplay/README.md airplay/NOTICE.md
%{backenddir}/
%dir %{_prefix}/lib/luma-cast
%dir %{_prefix}/lib/luma-cast/backends
%dir %{_libexecdir}/luma-cast
%{_libexecdir}/luma-cast/luma-cast-airplay
%{_datadir}/dbus-1/interfaces/org.projectluma.Cast1.Backend1.AirPlay.xml
%dir %{_datadir}/luma-cast
%dir %{_datadir}/luma-cast/backends
%{_datadir}/luma-cast/backends/airplay.backend
%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.AirPlay.service
%{_userunitdir}/luma-cast-backend-airplay.service
%{_userunitdir}/luma-nearby-route-airplay.service
%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.airplay.service
%dir %{_datadir}/luma-nearbyd
%dir %{_datadir}/luma-nearbyd/routes
%{_datadir}/luma-nearbyd/routes/airplay.route

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-@RELEASE@
- Media sessions on pyatv: HAP PIN pairing through luma-cast's code prompt,
  transient pair-verify, /play for video URLs and AirPlay 2 / RAOP for audio
  URLs, with MediaControl and MediaStatus
- Send Luma's own sender identity in AirPlay 2 SETUP and /play bodies instead
  of pyatv's iPhone model and OS
- Probe receivers with GET /info (screen size, frame rate, audio, pairing)
- Serve the airplay Beam route (media mode)
- Showing the screen stays behind LUMA_CAST_AIRPLAY_MIRROR=1
- Launcher in /usr/libexec/luma-cast; requires python3-pyatv

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- Implement org.projectluma.Cast1.Backend on luma-cast-backend-common, with the
  TV's code asked through luma-cast (CodeRequested/SubmitCode) and pairings kept
  in the keyring
- Present the screen from Luma Cast's encoded frames through /play: H.264 is
  repackaged as CMAF parts of a low-latency HLS stream served only to the
  receiver's address (no FairPlay, no mirroring protocol); StartStream no longer
  ends with unsupported-source
- MPL-2.0; requires luma-cast and luma-cast-backend-common instead of OpenH264;
  ships its backend descriptor, D-Bus activation and user unit

* Tue Sep 15 2026 Luma <dev@projectluma.org> - 0.1.0-1
- Initial AirPlay sender backend: discovery, transient/HomeKit pairing,
  screen->LL-HLS /play presentation, AirPlay 2 audio. Full type-110 mirroring
  gated behind the airplay_mirror build flag pending counsel review.
