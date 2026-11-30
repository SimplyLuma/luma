# SPDX-License-Identifier: MPL-2.0
%global backenddir %{_prefix}/lib/luma-cast/backends/dlna

Name:           luma-cast-dlna
Version:        0.1.0
Release:        1.luma.3%{?dist}
Summary:        DLNA fallback backend for Luma Cast

# Luma-original OS service code (ADR-034). gmrender-resurrect is used only as
# a separate test receiver and is not part of this package.
License:        MPL-2.0
URL:            https://projectluma.org
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  python3-pytest
BuildRequires:  python3-gobject-base
# tests/test_dlna.py imports the backend, which loads Gst through GObject introspection
BuildRequires:  gstreamer1
BuildRequires:  systemd-rpm-macros
# tests/test_route.py runs a backend on a private bus
BuildRequires:  dbus-daemon

Requires:       luma-cast
Supplements:    luma-cast
Enhances:       luma-cast
Requires:       python3
Requires:       python3-gobject-base
Requires:       gstreamer1
Requires:       gstreamer1-plugins-base
# h264parse, aacparse, mpegtsmux
Requires:       gstreamer1-plugins-bad-free
Requires:       gstreamer1-plugins-good
Requires:       luma-cast-backend-common = %{version}-%{release}
# AAC encoding when the core sends PCM. x86_64 only: Raspberry Pi 5 replaces
# bad-free and bad-free-libs with its own build, and Fedora's -extras requires
# the libs of its own release, so a generic ARM image carrying it cannot take the
# Pi override. A rich dependency, not %ifnarch: this package is noarch. Without
# -extras the backend picks another AAC encoder or sends PCM.
Recommends:     (gstreamer1-plugins-bad-free-extras if glibc(x86-64))

%description
The DLNA fallback backend for Luma Cast. It finds UPnP/DLNA media renderers
with SSDP, plays media URLs on them, and, for renderers that nothing better
reaches, shows the screen as a live MPEG-TS stream several seconds behind.
Luma ranks it below Google Cast, AirPlay and Miracast for the same device.

%package -n luma-cast-backend-common
Summary:        Shared Python helper for Luma Cast protocol backends
License:        MPL-2.0
BuildArch:      noarch
Requires:       python3-gobject-base

%description -n luma-cast-backend-common
luma_cast_backend implements the backend side of the luma-cast core's
internal D-Bus contract (org.projectluma.Cast1.Backend): bus name, object
export, typed dictionaries, file-descriptor hand-off, the core-only caller
rule and the idle exit, plus the LCF1 frame reader and test tools.

%prep
%autosetup -n %{name}-%{version}

%build
# Pure Python.

%install
install -d %{buildroot}%{backenddir} %{buildroot}%{python3_sitelib}
cp -r dlna/luma_cast_dlna %{buildroot}%{backenddir}/
cp -r common/luma_cast_backend %{buildroot}%{python3_sitelib}/
install -d %{buildroot}%{_libexecdir}/luma-cast
cat > %{buildroot}%{_libexecdir}/luma-cast/luma-cast-dlna <<'EOF'
#!/usr/bin/python3 -sP
import sys
sys.path.insert(0, "%{backenddir}")
from luma_cast_dlna.__main__ import main
sys.exit(main())
EOF
chmod 0755 %{buildroot}%{_libexecdir}/luma-cast/luma-cast-dlna
install -Dpm0644 dlna/data/dlna.backend %{buildroot}%{_datadir}/luma-cast/backends/dlna.backend
install -Dpm0644 dlna/data/org.projectluma.Cast1.Backend.DLNA.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.DLNA.service
install -Dpm0644 dlna/data/luma-cast-backend-dlna.service \
    %{buildroot}%{_userunitdir}/luma-cast-backend-dlna.service
# The same process serves luma-nearbyd as a Beam route (docs/beam/routes.md).
install -Dpm0644 dlna/data/dlna.route %{buildroot}%{_datadir}/luma-nearbyd/routes/dlna.route
install -Dpm0644 dlna/data/org.projectluma.Beam1.Route.dlna.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.dlna.service
ln -s luma-cast-backend-dlna.service %{buildroot}%{_userunitdir}/luma-nearby-route-dlna.service
%py_byte_compile %{python3} %{buildroot}%{backenddir}
%py_byte_compile %{python3} %{buildroot}%{python3_sitelib}/luma_cast_backend

%check
cd dlna
PYTHONPATH=%{buildroot}%{python3_sitelib} %{python3} -m pytest -q -p no:cacheprovider tests/test_dlna.py
cd ../common
PYTHONPATH=%{buildroot}%{python3_sitelib} %{python3} -m pytest -q -p no:cacheprovider tests/test_route.py tests/test_coreroute.py

%files
%license LICENSES/MPL-2.0.txt
%doc dlna/README.md
%{backenddir}/
%dir %{_prefix}/lib/luma-cast
%dir %{_prefix}/lib/luma-cast/backends
%dir %{_libexecdir}/luma-cast
%{_libexecdir}/luma-cast/luma-cast-dlna
%dir %{_datadir}/luma-cast
%dir %{_datadir}/luma-cast/backends
%{_datadir}/luma-cast/backends/dlna.backend
%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.DLNA.service
%{_userunitdir}/luma-cast-backend-dlna.service
%{_userunitdir}/luma-nearby-route-dlna.service
%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.dlna.service
%dir %{_datadir}/luma-nearbyd
%dir %{_datadir}/luma-nearbyd/routes
%{_datadir}/luma-nearbyd/routes/dlna.route

%files -n luma-cast-backend-common
%license LICENSES/MPL-2.0.txt
%{python3_sitelib}/luma_cast_backend/

%changelog
* Mon Nov 30 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-@RELEASE@
- luma-cast-backend-common: coreroute serves a Beam route through the
  luma-cast core for backends only the core may call (luma-cast-miracast);
  route casts name the core endpoint by backend; routes without media casts
  refuse them

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.3
- luma-cast-backend-common: Probe() support for capability probes (on_probe,
  timeout, probe-ms) and netprobe (HTTP, SSDP helpers)
- Probe a DLNA renderer: description, GetProtocolInfo sink list, audio codecs
  and the Wi-Fi Direct address Samsung TVs announce
- luma-cast-backend-common: every backend also serves luma-nearbyd as an
  org.projectluma.Beam1.Route (route.py, routecaps.py); probe answers use the
  Beam route capability keys
- Serve the dlna Beam route

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- gstreamer1-plugins-bad-free-extras is recommended on x86_64 only; on aarch64
  it conflicts with the Raspberry Pi 5 bad-free override

* Tue Sep 15 2026 Project Luma <dev@projectluma.org> - 0.1.0-1.luma.1
- DLNA fallback backend for Luma Cast (ADR-034): SSDP discovery, media
  playback and live MPEG-TS screen streaming.
- luma-cast-backend-common: the shared backend helper.
