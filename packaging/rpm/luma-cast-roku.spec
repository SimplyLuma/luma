# SPDX-License-Identifier: MPL-2.0
%global backenddir %{_prefix}/lib/luma-cast/backends/roku

Name:           luma-cast-roku
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Roku backend for Luma Cast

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
The Roku backend for Luma Cast. It finds Roku players and Roku TVs with SSDP,
reads their External Control Protocol (ECP) device info, checks whether the
Luma receiver channel is installed, and starts or closes it. The picture
itself travels over Beam to the receiver channel.

%prep
%autosetup -n %{name}-%{version}

%build
# Pure Python.

%install
install -d %{buildroot}%{backenddir}
cp -r roku/luma_cast_roku %{buildroot}%{backenddir}/
install -d %{buildroot}%{_libexecdir}/luma-cast
cat > %{buildroot}%{_libexecdir}/luma-cast/luma-cast-roku <<'EOS'
#!/usr/bin/python3 -sP
import sys
sys.path.insert(0, "%{backenddir}")
from luma_cast_roku.__main__ import main
sys.exit(main())
EOS
chmod 0755 %{buildroot}%{_libexecdir}/luma-cast/luma-cast-roku
install -Dpm0644 roku/data/roku.backend %{buildroot}%{_datadir}/luma-cast/backends/roku.backend
install -Dpm0644 roku/data/org.projectluma.Cast1.Backend.Roku.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.Roku.service
install -Dpm0644 roku/data/luma-cast-backend-roku.service \
    %{buildroot}%{_userunitdir}/luma-cast-backend-roku.service
# The same process serves luma-nearbyd as a Beam route (docs/beam/routes.md).
install -Dpm0644 roku/data/roku.route %{buildroot}%{_datadir}/luma-nearbyd/routes/roku.route
install -Dpm0644 roku/data/org.projectluma.Beam1.Route.roku.service \
    %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.roku.service
ln -s luma-cast-backend-roku.service %{buildroot}%{_userunitdir}/luma-nearby-route-roku.service
%py_byte_compile %{python3} %{buildroot}%{backenddir}

%check
cd roku
%{python3} -m pytest -q -p no:cacheprovider tests/test_roku.py

%files
%license LICENSES/MPL-2.0.txt
%doc roku/README.md
%{backenddir}/
%dir %{_prefix}/lib/luma-cast
%dir %{_prefix}/lib/luma-cast/backends
%dir %{_libexecdir}/luma-cast
%{_libexecdir}/luma-cast/luma-cast-roku
%dir %{_datadir}/luma-cast
%dir %{_datadir}/luma-cast/backends
%{_datadir}/luma-cast/backends/roku.backend
%{_datadir}/dbus-1/services/org.projectluma.Cast1.Backend.Roku.service
%{_userunitdir}/luma-cast-backend-roku.service
%{_userunitdir}/luma-nearby-route-roku.service
%{_datadir}/dbus-1/services/org.projectluma.Beam1.Route.roku.service
%dir %{_datadir}/luma-nearbyd
%dir %{_datadir}/luma-nearbyd/routes
%{_datadir}/luma-nearbyd/routes/roku.route

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- Roku backend for Luma Cast (ADR-060): SSDP discovery, capability probe,
  Luma receiver app launch and stop.
