# SPDX-License-Identifier: MPL-2.0
# Beam's browser receiver (ADR-060): the sender-side WebRTC gateway, the LAN signalling
# server and the receiver page any browser opens with a room code.

Name:           luma-beam-web
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Beam to any browser over WebRTC with a room code
# luma-beam-web: MPL-2.0. The page's inline icons are Lucide (ISC), parts of which
# come from Feather (MIT).
License:        MPL-2.0 AND ISC AND MIT
URL:            https://projectluma.org/developer/platform/beam
Source0:        luma-beam-web.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel >= 3.11
BuildRequires:  python3-gobject
BuildRequires:  nodejs
BuildRequires:  gstreamer1
BuildRequires:  gstreamer1-plugins-base
BuildRequires:  gstreamer1-plugins-good
BuildRequires:  gstreamer1-plugins-bad-free
BuildRequires:  libnice-gstreamer1
BuildRequires:  libsoup3
Requires:       python3 >= 3.11
Requires:       python3-gobject
Requires:       libsoup3
Requires:       gstreamer1
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugins-good
Requires:       gstreamer1-plugins-bad-free
Requires:       libnice-gstreamer1
Requires:       pipewire-gstreamer
Recommends:     avahi-tools
Recommends:     qrencode
# H.264 for browsers: VA-API (plugins-bad-free) or OpenH264; VP8 otherwise.
Suggests:       gstreamer1-plugin-openh264

%description
Beam to any device with a modern browser. luma-beam-web serves a receiver page from
the Luma sender on the LAN; the browser proves the room code the sender shows
(SPAKE2, RFC 9382), the sender approves it, and the stream (H.264 or VP8 with Opus)
goes over WebRTC, with an optional input back-channel. No cloud service is involved.
The Beam service runs `luma-beam-web serve` for each browser session and reads its
status as JSON lines.

%prep
%autosetup -n luma-beam-web

%build

%install
install -d %{buildroot}%{python3_sitelib}/luma_beam_web
install -m 0644 luma_beam_web/*.py %{buildroot}%{python3_sitelib}/luma_beam_web/
install -D -m 0755 bin/luma-beam-web %{buildroot}%{_bindir}/luma-beam-web
install -d %{buildroot}%{_datadir}/luma-beam-web/web
install -m 0644 web/index.html web/app.mjs web/receiver.mjs web/beam-crypto.mjs web/style.css web/icon.svg \
  %{buildroot}%{_datadir}/luma-beam-web/web/

%check
%{python3} -m py_compile %{buildroot}%{python3_sitelib}/luma_beam_web/*.py
PYTHONPATH=$PWD %{python3} -m unittest discover -s tests -p "test_*.py" -v
# The installed command finds the installed page.
PYTHONPATH=%{buildroot}%{python3_sitelib} LUMA_BEAM_WEB_ROOT=%{buildroot}%{_datadir}/luma-beam-web/web \
  %{python3} %{buildroot}%{_bindir}/luma-beam-web --help >/dev/null

%files
%license LICENSES/MPL-2.0.txt LICENSES/ISC-lucide.txt
%doc README.md
%{_bindir}/luma-beam-web
%{python3_sitelib}/luma_beam_web/
%{_datadir}/luma-beam-web/

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- Browser receiver: WebRTC gateway, LAN signalling with SPAKE2 room codes, receiver page.
