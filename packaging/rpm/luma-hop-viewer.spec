# SPDX-License-Identifier: Apache-2.0
# The Hop viewer (org.projectluma.Hop, docs/hop): the LumaUI window luma-hop opens for a session, around an RDP
# view (libfreerdp3) of the other device. luma-hop starts it and feeds it the session on stdin.
Name:           luma-hop-viewer
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        The Hop window: see and use your other devices
# The program: Apache-2.0. The app icon (data/icons): Luma icon-family artwork, CC-BY-SA-4.0, drawn on Lucide
# monitor-up geometry, ISC.
License:        Apache-2.0 AND CC-BY-SA-4.0 AND ISC
URL:            https://gitlab.com/simplyluma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-hop-viewer.sh: src/luma-hop-viewer with the licence texts.
Source0:        luma-hop-viewer-%{version}.tar.gz
BuildRequires:  gcc
BuildRequires:  meson >= 1.3
BuildRequires:  ninja-build
BuildRequires:  pkgconfig(glib-2.0) >= 2.80
BuildRequires:  pkgconfig(gio-2.0) >= 2.80
BuildRequires:  pkgconfig(gtk4) >= 4.16
BuildRequires:  pkgconfig(freerdp3) >= 3.10
BuildRequires:  pkgconfig(freerdp-client3) >= 3.10
BuildRequires:  pkgconfig(winpr3) >= 3.10
# LumaUI-1 (luma-ui-1.pc) with the window subject the Hop window puts in the identity's place.
BuildRequires:  luma-developer-platform-devel >= 0.1.0-@RELEASE:luma-developer-platform@
BuildRequires:  pkgconfig(luma-ui-1)
BuildRequires:  pkgconfig(json-glib-1.0)
# %%check: data validation, and the GTK tests on a virtual display with their own session bus.
BuildRequires:  desktop-file-utils
BuildRequires:  appstream
BuildRequires:  python3
BuildRequires:  dbus-daemon
BuildRequires:  xorg-x11-server-Xvfb
BuildRequires:  xorg-x11-xauth
Requires:       luma-developer-platform%{?_isa} >= 0.1.0-@RELEASE:luma-developer-platform@
Requires:       hicolor-icon-theme
# Sessions come from the Hop service (org.projectluma.Hop1).
Recommends:     luma-hop

%description
Hop's window. It shows another of the account's devices: the remote screen
scaled to fit with its shape kept, or at its actual size; keyboard by scancode,
pointer, scrolling and touch; the clipboard both ways and files sent across;
full screen and the other device's displays. Signing in, waiting for approval
and why a session ended are shown in the same window. luma-hop runs it for each
session over a private unix socket; the viewer never opens a network connection
of its own.

%prep
%autosetup -n luma-hop-viewer-%{version}

%build
%meson
%meson_build

%install
%meson_install

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/org.projectluma.Hop.desktop
appstreamcli validate --no-net --explain %{buildroot}%{_metainfodir}/org.projectluma.Hop.metainfo.xml
grep -qxF 'Exec=%{_libexecdir}/luma-hop-viewer --gapplication-service' \
  %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Hop.service
test -x %{buildroot}%{_libexecdir}/luma-hop-viewer
# The live suite needs a gnome-remote-desktop host and runs in the viewer's own test rig; every other test runs
# here on a virtual display, and a skip (exit 77) is a failure.
test_runtime=$(mktemp -d)
chmod 0700 "$test_runtime"
xvfb-run -a --server-args="-screen 0 1920x1080x24" dbus-run-session -- \
  env GSK_RENDERER=cairo GTK_A11Y=none XDG_RUNTIME_DIR="$test_runtime" \
  meson test -C %{_vpath_builddir} --no-rebuild --print-errorlogs --num-processes 1 --no-suite remote-view-live
python3 - <<'PY_CHECK'
import json
from pathlib import Path
rows = [json.loads(line) for line in Path("%{_vpath_builddir}/meson-logs/testlog.json").read_text().splitlines() if line.strip()]
names = {row["name"].split(":", 1)[-1] for row in rows}
expected = {"hop-model", "hop-session", "hop-window", "hop-app", "desktop-file", "metainfo", "app-icon"} | {f"remote-view-{t}" for t in ("geometry", "keys", "clipfmt", "pipeline")}
assert expected <= names, sorted(expected - names)
bad = [(row["name"], row["result"]) for row in rows if row["result"] != "OK" or row["returncode"] != 0]
assert not bad, bad
print(f"luma-hop-viewer: {len(rows)} meson tests passed, zero skips")
PY_CHECK

%files
%license LICENSE.md LICENSES/Apache-2.0.txt data/icons/LICENSES/CC-BY-SA-4.0.txt data/icons/LICENSES/ISC-Lucide.txt
%{_libexecdir}/luma-hop-viewer
%{_datadir}/applications/org.projectluma.Hop.desktop
%{_datadir}/dbus-1/services/org.projectluma.Hop.service
%{_metainfodir}/org.projectluma.Hop.metainfo.xml
%{_datadir}/icons/hicolor/scalable/apps/org.projectluma.Hop.svg

%changelog
* Mon Nov 30 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First release: the Hop window on LumaUI around a libfreerdp3 remote view
