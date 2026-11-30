# SPDX-License-Identifier: MPL-2.0

Name:           luma-cast
Version:        0.1.0
Release:        1.luma.7.p3%{?dist}
Summary:        Cast this computer to TVs and conference-room screens
License:        MPL-2.0
URL:            https://projectluma.org/developer/platform/cast
Source0:        luma-cast.tar.gz

BuildArch:      noarch
BuildRequires:  meson >= 1.3
BuildRequires:  ninja-build
BuildRequires:  python3-devel >= 3.11
BuildRequires:  systemd-rpm-macros
BuildRequires:  glib2-devel
BuildRequires:  python3-gobject
BuildRequires:  python3-cairo
BuildRequires:  gstreamer1-plugins-base
BuildRequires:  gstreamer1-plugins-good
Requires:       python3 >= 3.11
Requires:       python3-gobject
Requires:       python3-cairo
Requires:       gdk-pixbuf2
Requires:       pango
Requires:       gsettings-desktop-schemas
Requires:       gstreamer1
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugins-good
Requires:       gstreamer1-plugins-bad-free
Requires:       pipewire-gstreamer
Requires:       pipewire-utils
Recommends:     python3-systemd
# Hardware encoding (VA-API) and H.264 in software, when present.
Recommends:     libva-intel-media-driver
Suggests:       gstreamer1-plugin-openh264

%description
Luma Cast is the session service behind Quick Settings › Cast (ADR-034). It
merges every protocol backend (Google Cast, AirPlay, Miracast, MS-MICE, DLNA)
into one list of screens, remembers them, and runs one cast at a time: the
entire screen, a new screen to the right of this one, one display, or one app
presented on the wallpaper. It captures through Mutter's ScreenCast API,
composes on the GPU, encodes with VA-API or in software, changes and restores
the display for "optimize for the receiver" (with a guard process that restores
it even if the service is killed), and hands the stream to the protocol backend.
The `luma-cast` command lists screens and starts and stops casts.

%package loopback
Summary:        A test screen for Luma Cast that decodes what it receives
Requires:       %{name} = %{version}-%{release}

%description loopback
A receiver without a network, used by Luma Cast's tests and as the reference
implementation of the backend interface. Installing it adds a "Loopback TV"
test backend under /usr/share/luma-cast/test-backends; it appears in the Cast
list only when LUMA_CAST_BACKEND_DIRS points there. Not for everyday systems.

%prep
%autosetup -n luma-cast

%build
%meson
%meson_build

%install
%meson_install

%check
PYTHONPATH=$PWD %{python3} -m unittest discover -s tests -p "test_*.py" -v
# Every module the tests import is installed (a missing one stops luma-cast-service at import).
for f in luma_cast/*.py; do test -f "%{buildroot}%{python3_sitelib}/$f" || { echo "not installed: $f"; exit 1; }; done
glib-compile-schemas --strict --dry-run data/glib-2.0
# The first-boot setup session runs Cast (ADR-034); the greeter and system accounts do not.
conf=%{buildroot}%{_userunitdir}/luma-cast.service.d/10-luma-person-session.conf
grep -qxF 'ConditionUser=!@system' "$conf"
grep -qxF 'ConditionGroup=!gdm' "$conf"
! grep -q 'gnome-initial-setup' "$conf"
test "$(readlink -f %{buildroot}%{_userunitdir}/luma-cast-.service.d/10-luma-person-session.conf)" = "$(readlink -f "$conf")"

%post
%systemd_user_post luma-cast.service

%preun
%systemd_user_preun luma-cast.service

%files
%license LICENSES/MPL-2.0.txt
%{_bindir}/luma-cast
%{_libexecdir}/luma-cast-service
%{python3_sitelib}/luma_cast/
%{_datadir}/dbus-1/interfaces/org.projectluma.Cast1.xml
%{_datadir}/dbus-1/interfaces/org.projectluma.Cast1.Backend.xml
%{_datadir}/dbus-1/services/org.projectluma.Cast1.service
%{_userunitdir}/luma-cast.service
%dir %{_userunitdir}/luma-cast.service.d
%{_userunitdir}/luma-cast.service.d/10-luma-person-session.conf
%dir %{_userunitdir}/luma-cast-.service.d
%{_userunitdir}/luma-cast-.service.d/10-luma-person-session.conf
%{_datadir}/glib-2.0/schemas/org.projectluma.cast.gschema.xml
%dir %{_datadir}/luma-cast
%dir %{_datadir}/luma-cast/backends

%files loopback
%license LICENSES/MPL-2.0.txt
%dir %{_libexecdir}/luma-cast
%{_libexecdir}/luma-cast/luma-cast-loopback
%dir %{_datadir}/luma-cast/test-backends
%{_datadir}/luma-cast/test-backends/loopback.backend
%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.Loopback.service

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.6
- luma-cast.service and the backend units (luma-cast-.service.d) replace Luma's
  person-session drop-in: Cast runs in GDM's first-boot setup session again
  (ADR-034), still not for the greeter or system accounts

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.4
- Write one journal line per cast naming the video encoder, whether it is
  hardware (VA-API) or a software fallback, and why each other candidate was
  skipped (fields LUMA_CAST_ENCODER, LUMA_CAST_HARDWARE, LUMA_CAST_ENCODER_REASON,
  LUMA_CAST_ENCODERS_TRIED); a software fallback is logged as a notice
- Encoder probing initializes GStreamer itself, so an element is never reported
  as missing by mistake

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.3
- Refresh a backend's Capabilities when it changes, follow the Miracast
  backend's Wi-Fi Direct device for WifiDirectAvailable and signal changes, and
  pass allow-wifi-direct to Connect as wifi-direct (b03b0199; required by
  luma-cast-miracast)
- Include the null-sink sound output and Change() sound fix described in .2,
  which was built but never published

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- Probe each video encoder in a short-lived child process and stop at the first
  that works, so an encoder that aborts or hangs (SVT-AV1 on a failed allocation)
  can no longer stall the service
- Skip hidden and unreadable backend descriptors instead of failing to start
- Play cast sound through a PipeWire null sink captured at its monitor, so a
  silent computer no longer stalls the cast pipeline; the sink dies with the
  service even after SIGKILL
- Keep sound on the receiver when the source changes (it was put back on the
  laptop), and say which element refused when a pipeline cannot start

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First Luma Cast service: device merge and ranking, sessions, screen, extend,
  display and one-app capture with GPU composition, optimize-for with guarded
  restore, VA-API and software encoding, per-session sound output, privacy
  curtain, lock handling, journal lines, loopback test backend and CLI
