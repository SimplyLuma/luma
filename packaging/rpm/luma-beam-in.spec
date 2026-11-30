# SPDX-License-Identifier: MPL-2.0
%global moddir %{_prefix}/lib/luma-beam-in

Name:           luma-beam-in
Version:        0.1.0
Release:        1.luma.3%{?dist}
Summary:        Beam cast-in bridges: receive from other ecosystems

# Luma-original runtime (ADR-060 section 3, In). The bridges run third-party
# receivers (Fedora's, librespot from Luma) as separate processes; each passed
# the review in docs/beam/provenance/.
License:        MPL-2.0
URL:            https://projectluma.org
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  python3-pytest
BuildRequires:  systemd-rpm-macros

Requires:       python3
Requires:       glib2
Requires:       systemd
# The AirPlay bridge failed its provenance review (docs/beam/provenance/airplay.md).
Obsoletes:      luma-beam-in-airplay < 0.1.0-1.luma.4

%description
Runs Beam's cast-in bridges under Beam's receiver settings (reach, room mode,
room code): each bridge is a separate, sandboxed user service with no session
bus and no access to keys. A bridge is off while reach is Nobody; a TV in room
mode advertises without asking.

%package dlna
Summary:        Beam DLNA/UPnP media renderer bridge (Rygel)
Requires:       %{name} = %{version}-%{release}
Requires:       rygel
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugins-good
Supplements:    %{name}

%description dlna
A UPnP/DLNA media renderer (Rygel's Playbin renderer only, no media server)
run as a sandboxed bridge. UPnP cannot ask first, so it runs only in room mode.

%package youtube
Summary:        Beam YouTube receiver bridge (lounge screen, mpv, yt-dlp)
Requires:       %{name} = %{version}-%{release}
Requires:       mpv
Requires:       yt-dlp
Supplements:    %{name}

%description youtube
Lets YouTube apps play on this screen: a YouTube lounge screen linked with a
TV code shown on screen (or found over DIAL in room mode), playing with mpv and
yt-dlp as a sandboxed bridge under Beam's receiver settings.

%package jellyfin
Summary:        Beam Jellyfin cast target bridge (mpv)
Requires:       %{name} = %{version}-%{release}
Requires:       mpv
Requires:       python3-websocket-client
Supplements:    %{name}

%description jellyfin
Appears as a cast target in Jellyfin apps after a Quick Connect sign-in from
the person's own account, and plays in mpv, as a sandboxed bridge under Beam's
receiver settings.

%package spotify
Summary:        Beam Spotify Connect receiver bridge (librespot)
Requires:       %{name} = %{version}-%{release}
Requires:       librespot
Supplements:    %{name}

%description spotify
A Spotify Connect receiver (librespot) run as a sandboxed bridge. In room mode
anyone on the network can pick it in their Spotify app; otherwise it appears
only on the person's own account, signed in with spotify-sign-in.

%prep
%autosetup -n %{name}-%{version}

%build
# Pure Python.

%install
install -d %{buildroot}%{moddir}
cp -r luma_beam_in %{buildroot}%{moddir}/
install -d %{buildroot}%{_libexecdir}/luma-beam-in
cat > %{buildroot}%{_libexecdir}/luma-beam-in/luma-beam-in <<'PYEOF'
#!/usr/bin/python3 -sP
import sys
sys.path.insert(0, "%{moddir}")
from luma_beam_in.__main__ import main
sys.exit(main())
PYEOF
chmod 0755 %{buildroot}%{_libexecdir}/luma-beam-in/luma-beam-in
cat > %{buildroot}%{_libexecdir}/luma-beam-in/spotify-sign-in <<'PYEOF'
#!/usr/bin/python3 -sP
import sys
sys.path.insert(0, "%{moddir}")
from luma_beam_in.bridges.spotify import main
sys.exit(main())
PYEOF
chmod 0755 %{buildroot}%{_libexecdir}/luma-beam-in/spotify-sign-in
install -Dpm0644 data/config/receiver.conf %{buildroot}%{_datadir}/luma/beam/receiver.conf
install -d %{buildroot}%{_sysconfdir}/luma/beam
for unit in luma-beam-in@.service luma-beam-in.target luma-beam-in-settings.path \
            luma-beam-in-settings.service luma-beam-in-notify.path luma-beam-in-notify.service; do
  install -Dpm0644 data/systemd/$unit %{buildroot}%{_userunitdir}/$unit
done
install -Dpm0644 data/systemd/80-luma-beam-in.preset %{buildroot}%{_userpresetdir}/80-luma-beam-in.preset
install -d %{buildroot}%{_userunitdir}/luma-beam-in.target.wants
for bridge in dlna youtube jellyfin spotify; do
  ln -s ../luma-beam-in@.service %{buildroot}%{_userunitdir}/luma-beam-in.target.wants/luma-beam-in@$bridge.service
done
%py_byte_compile %{python3} %{buildroot}%{moddir}

%check
%{python3} -m pytest -q -p no:cacheprovider tests

%post
%systemd_user_post luma-beam-in.target luma-beam-in-settings.path luma-beam-in-notify.path

%preun
%systemd_user_preun luma-beam-in.target luma-beam-in-settings.path luma-beam-in-notify.path

%files
%license LICENSES/MPL-2.0.txt
%doc README.md
%{moddir}/
%dir %{_libexecdir}/luma-beam-in
%{_libexecdir}/luma-beam-in/luma-beam-in
%dir %{_datadir}/luma
%dir %{_datadir}/luma/beam
%{_datadir}/luma/beam/receiver.conf
%dir %{_sysconfdir}/luma
%dir %{_sysconfdir}/luma/beam
%{_userunitdir}/luma-beam-in@.service
%{_userunitdir}/luma-beam-in.target
%{_userunitdir}/luma-beam-in-settings.path
%{_userunitdir}/luma-beam-in-settings.service
%{_userunitdir}/luma-beam-in-notify.path
%{_userunitdir}/luma-beam-in-notify.service
%dir %{_userunitdir}/luma-beam-in.target.wants
%{_userpresetdir}/80-luma-beam-in.preset

%files dlna
%{_userunitdir}/luma-beam-in.target.wants/luma-beam-in@dlna.service

%files youtube
%{_userunitdir}/luma-beam-in.target.wants/luma-beam-in@youtube.service

%files jellyfin
%{_userunitdir}/luma-beam-in.target.wants/luma-beam-in@jellyfin.service

%files spotify
%{_libexecdir}/luma-beam-in/spotify-sign-in
%{_userunitdir}/luma-beam-in.target.wants/luma-beam-in@spotify.service

%changelog
* Mon Nov 30 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-@RELEASE@
- Spotify Connect bridge (librespot).
- Bridge unit: bind the Wayland, PipeWire and pulse sockets and the receiver
  settings back in under ProtectHome=tmpfs; runtime directory for state.
- DLNA: GSettings in memory; provenance review.
- Drop the AirPlay bridge: UxPlay embeds FairPlay key material extracted from
  Apple software.

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.3
- Jellyfin cast target bridge (Quick Connect sign-in, mpv).

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- YouTube receiver bridge: lounge screen with TV code pairing, DIAL in room
  mode, mpv and yt-dlp playback.

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- Beam cast-in runtime, AirPlay receiver (UxPlay) and DLNA renderer (Rygel)
  bridges.
