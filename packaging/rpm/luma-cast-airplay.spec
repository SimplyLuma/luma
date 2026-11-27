# SPDX-License-Identifier: MPL-2.0
%global backenddir %{_libexecdir}/luma-cast/backends/airplay

Name:           luma-cast-airplay
Version:        0.1.0
Release:        1.luma.2%{?dist}
Summary:        AirPlay sender backend for Luma Cast (ADR-034)

# Luma-original code is MPL-2.0 (an OS product service). The package
# ships no third-party or Apple-derived material.
License:        MPL-2.0
URL:            https://projectluma.org
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  systemd-rpm-macros
Requires:       python3
Requires:       python3-cryptography
Requires:       python3-zeroconf
Requires:       python3-gobject
Requires:       gstreamer1
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugins-bad-free
# mp4mux (fragmented MP4) packages the core's H.264 as CMAF parts for /play.
Requires:       gstreamer1-plugins-good
# Capture and encoding belong to the luma-cast core (VA-API H.264 through
# libva-intel-media-driver, software fallback); the backend never pulls in
# OpenH264 itself.
Requires:       luma-cast >= 0.1.0-1.luma.2
# The backend is built on the shared helper for Luma Cast backends.
Requires:       luma-cast-backend-common
# Keyring for HomeKit credentials.
Recommends:     python3-secretstorage

# The full type-110 mirror path is NOT built in by default. It is gated behind
# this flag AND a runtime refusal pending counsel review (see the feature doc).
%bcond_with     airplay_mirror

%description
The AirPlay sender backend for Luma Cast. It discovers Apple TV and AirPlay 2
TV receivers, pairs (transient or HomeKit PIN), and presents the screen through
the low-latency HLS "play URL" path plus AirPlay 2 audio — an interoperability
implementation that ships no FairPlay or Apple-derived code. Full screen
mirroring is gated pending legal review; see
%{_docdir}/%{name}/airplay-sender.md.

%prep
%autosetup -n %{name}-%{version}

%build
# Pure-Python backend; nothing to compile.

%install
install -d %{buildroot}%{backenddir}
cp -r luma_cast_airplay %{buildroot}%{backenddir}/
install -d %{buildroot}%{backenddir}/tools
install -m0755 tools/airplay_probe.py %{buildroot}%{backenddir}/tools/

# D-Bus interface description (provisional; aligned to the core's backend API).
install -d %{buildroot}%{_datadir}/dbus-1/interfaces
install -m0644 data/org.projectluma.Cast1.Backend1.AirPlay.xml \
    %{buildroot}%{_datadir}/dbus-1/interfaces/

# Backend registration: descriptor, D-Bus activation and the user unit.
install -Dm0644 data/airplay.backend %{buildroot}%{_datadir}/luma-cast/backends/airplay.backend
install -Dm0644 data/org.projectluma.Cast1.Backend.AirPlay.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.AirPlay.service
install -Dm0644 data/luma-cast-backend-airplay.service \
    %{buildroot}%{_userunitdir}/luma-cast-backend-airplay.service

# Launcher.
install -d %{buildroot}%{_bindir}
cat > %{buildroot}%{_bindir}/luma-cast-airplay <<'EOF'
#!/bin/sh
exec python3 -m luma_cast_airplay "$@"
EOF
chmod 0755 %{buildroot}%{_bindir}/luma-cast-airplay

# Make the package importable.
install -d %{buildroot}%{python3_sitelib}
ln -s %{backenddir}/luma_cast_airplay \
    %{buildroot}%{python3_sitelib}/luma_cast_airplay

%if %{with airplay_mirror}
# The gated mirror path is compiled in but still refuses at runtime until
# counsel clears it. Building with mirror does not make it shippable.
echo "WARNING: built with --with airplay_mirror; still runtime-gated." >&2
%endif

%files
%license LICENSE.md
%doc README.md NOTICE.md
%{backenddir}/
%{python3_sitelib}/luma_cast_airplay
%{_bindir}/luma-cast-airplay
%{_datadir}/dbus-1/interfaces/org.projectluma.Cast1.Backend1.AirPlay.xml
%{_datadir}/luma-cast/backends/airplay.backend
%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.AirPlay.service
%{_userunitdir}/luma-cast-backend-airplay.service

%changelog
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
