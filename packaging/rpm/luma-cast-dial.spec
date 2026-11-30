# SPDX-License-Identifier: MPL-2.0
%global backenddir %{_prefix}/lib/luma-cast/backends/dial

Name:           luma-cast-dial
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        DIAL backend for Luma Cast

# Luma-original OS service code (ADR-060).
License:        MPL-2.0
URL:            https://projectluma.org
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  python3-pytest
BuildRequires:  python3-gobject-base
BuildRequires:  systemd-rpm-macros
# %check imports luma_cast_backend
BuildRequires:  luma-cast-backend-common >= 0.1.0-@RELEASE:luma-cast-dlna@

Requires:       luma-cast
Supplements:    luma-cast
Enhances:       luma-cast
Requires:       python3
Requires:       python3-gobject-base
Requires:       luma-cast-backend-common >= 0.1.0-@RELEASE:luma-cast-dlna@

%description
The DIAL backend for Luma Cast. It finds Fire TV devices and other DIAL
receivers with SSDP, checks whether the Luma receiver app is installed, and
starts or stops it. The picture itself travels over Beam to the receiver app.
Rokus that also answer DIAL report the same identifiers as the Roku backend,
so Luma shows one device.

%prep
%autosetup -n %{name}-%{version}

%build
# Pure Python.

%install
install -d %{buildroot}%{backenddir}
cp -r dial/luma_cast_dial %{buildroot}%{backenddir}/
install -d %{buildroot}%{_libexecdir}/luma-cast
cat > %{buildroot}%{_libexecdir}/luma-cast/luma-cast-dial <<'EOS'
#!/usr/bin/python3 -sP
import sys
sys.path.insert(0, "%{backenddir}")
from luma_cast_dial.__main__ import main
sys.exit(main())
EOS
chmod 0755 %{buildroot}%{_libexecdir}/luma-cast/luma-cast-dial
install -Dpm0644 dial/data/dial.backend %{buildroot}%{_datadir}/luma-cast/backends/dial.backend
install -Dpm0644 dial/data/org.projectluma.Cast1.Backend.DIAL.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.DIAL.service
install -Dpm0644 dial/data/luma-cast-backend-dial.service \
    %{buildroot}%{_userunitdir}/luma-cast-backend-dial.service
# The same process serves luma-nearbyd as a Beam route (docs/beam/routes.md).
install -Dpm0644 dial/data/dial.route %{buildroot}%{_datadir}/luma-nearbyd/routes/dial.route
install -Dpm0644 dial/data/org.projectluma.Beam1.Route.dial.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.dial.service
ln -s luma-cast-backend-dial.service %{buildroot}%{_userunitdir}/luma-nearby-route-dial.service
%py_byte_compile %{python3} %{buildroot}%{backenddir}

%check
cd dial
%{python3} -m pytest -q -p no:cacheprovider tests/test_dial.py

%files
%license LICENSES/MPL-2.0.txt
%doc dial/README.md
%{backenddir}/
%dir %{_prefix}/lib/luma-cast
%dir %{_prefix}/lib/luma-cast/backends
%dir %{_libexecdir}/luma-cast
%{_libexecdir}/luma-cast/luma-cast-dial
%dir %{_datadir}/luma-cast
%dir %{_datadir}/luma-cast/backends
%{_datadir}/luma-cast/backends/dial.backend
%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.DIAL.service
%{_userunitdir}/luma-cast-backend-dial.service
%{_userunitdir}/luma-nearby-route-dial.service
%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.dial.service
%dir %{_datadir}/luma-nearbyd
%dir %{_datadir}/luma-nearbyd/routes
%{_datadir}/luma-nearbyd/routes/dial.route

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- DIAL backend for Luma Cast (ADR-060): SSDP discovery, capability probe,
  Luma receiver app launch and stop.
