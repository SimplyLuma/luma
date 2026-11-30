# SPDX-License-Identifier: Apache-2.0
Name:           luma-nearby-hand
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Hand/1 nearby sharing for Luma Nearby
License:        Apache-2.0
URL:            https://projectluma.org
BuildArch:      noarch
Source0:        %{name}.tar.gz
Source1:        LICENSE.md
BuildRequires:  python3
BuildRequires:  python3-pytest
BuildRequires:  python3dist(cryptography)
Requires:       python3
Requires:       python3dist(cryptography)
Recommends:     libnotify

%description
Reference implementation of Hand/1, Luma's open nearby sharing protocol:
offers, accept/decline/block, resumable transfers with integrity checks,
receipts, reach levels and one-time codes. luma-nearbyd hosts it; the
luma-nearby-hand command runs it on the stand-in transport. Nothing listens
until reach is set above Nobody and the service is started.

%prep
%setup -q -n luma-nearby-hand
cp %{SOURCE1} LICENSE.md

%build

%install
install -d %{buildroot}%{_datadir}/luma-nearby-hand/luma_nearby_hand
install -m 0644 luma_nearby_hand/*.py %{buildroot}%{_datadir}/luma-nearby-hand/luma_nearby_hand/
install -D -m 0755 bin/luma-nearby-hand %{buildroot}%{_bindir}/luma-nearby-hand
install -D -m 0644 data/dbus/org.projectluma.Nearby1.Hand.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.Nearby1.Hand.xml

%check
%{__python3} -m pytest -q -p no:cacheprovider tests

%files
%license LICENSE.md
%doc README.md
%{_bindir}/luma-nearby-hand
%{_datadir}/luma-nearby-hand
%{_datadir}/dbus-1/interfaces/org.projectluma.Nearby1.Hand.xml

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- Hand/1 reference implementation and stand-in transport.
