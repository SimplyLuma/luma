# SPDX-License-Identifier: Apache-2.0
Name:           luma-nearby-bridge-localsend
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        LocalSend 2 bridge for Luma Nearby
License:        Apache-2.0
URL:            https://projectluma.org
BuildArch:      noarch
Source0:        %{name}.tar.gz
Source1:        LICENSE.md
BuildRequires:  python3
BuildRequires:  python3-pytest
BuildRequires:  openssl
Requires:       python3
Requires:       openssl

%description
Lets Luma Nearby send to and receive from devices running LocalSend
(protocol v2: multicast discovery and HTTPS on the local network). The Nearby
host starts it as a sandboxed helper and talks to it over bridge/1; received
files are written only to the staging directory the host gives it.

%prep
%setup -q -n localsend
cp %{SOURCE1} LICENSE.md

%build

%install
install -D -m 0755 luma-nearby-bridge-localsend %{buildroot}%{_libexecdir}/luma-nearby-bridge-localsend

%check
%{__python3} -m pytest -q -p no:cacheprovider tests

%files
%license LICENSE.md
%doc README.md
%{_libexecdir}/luma-nearby-bridge-localsend

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- LocalSend 2 bridge (bridge/1): discovery, files and text both ways.
