# SPDX-License-Identifier: Apache-2.0
# srptools: SRP-6a (RFC 5054) client and server. pyatv uses it for HomeKit (HAP)
# pairing with AirPlay receivers (luma-cast-airplay). Fedora 44 does not ship it.
# 1.0.1 is the release pyatv 0.18.0 is tested with (requirements/requirements.txt):
# 2.0.0 makes the session constructors' private value keyword-only, which pyatv
# passes positionally.
# Licence check (1.0.1 sdist): LICENSE is the BSD 3-clause text; PyPI metadata
# License: BSD 3-Clause License. Pure Python; nothing bundled.
%global pypi_name srptools

Name:           python-%{pypi_name}
Version:        1.0.1
Release:        1.luma.1%{?dist}
Summary:        Secure Remote Password (SRP-6a) protocol implementation
License:        BSD-3-Clause
URL:            https://github.com/idlesign/srptools
Source0:        https://files.pythonhosted.org/packages/source/s/%{pypi_name}/%{pypi_name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  pyproject-rpm-macros
BuildRequires:  python3-pip
BuildRequires:  python3-setuptools
BuildRequires:  python3-wheel
BuildRequires:  python3-six
BuildRequires:  python3-pytest

%global _description %{expand:
srptools implements the Secure Remote Password protocol (SRP-6a, RFC 5054):
password-authenticated key agreement without sending the password, as a client
and server session API.}

%description %{_description}

%package -n     python3-%{pypi_name}
Summary:        %{summary}

%description -n python3-%{pypi_name} %{_description}

%prep
%autosetup -n %{pypi_name}-%{version}

%build
%pyproject_wheel

%install
%pyproject_install
# The srptools command needs click (the cli extra); only the library is shipped.
rm %{buildroot}%{_bindir}/srptools
%pyproject_save_files -l %{pypi_name}

%check
%pyproject_check_import -e srptools.cli
%pytest -v tests

%files -n python3-%{pypi_name} -f %{pyproject_files}
%doc README.rst CHANGELOG

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 1.0.1-1.luma.1
- First package: srptools 1.0.1, for pyatv
