# SPDX-License-Identifier: Apache-2.0
# pyatv: client library for AirPlay receivers and Apple TVs (discovery, HAP
# pairing, AirPlay media URLs, RAOP/AirPlay 2 audio, remote control). The
# luma-cast-airplay backend runs on it. Fedora 44 does not ship it.
# Licence check (0.18.0 sdist): LICENSE.md is the MIT text; pyproject.toml
# license = "MIT"; PyPI metadata License-Expression: MIT. Pure Python; nothing
# bundled (the MRP .proto schemas are pyatv's own, MIT).
#
# Fedora 44 dependencies older than upstream's floors (base_versions.txt):
# - protobuf 3.19.6 (floor 6.31.1). The shipped *_pb2.py are protoc 6.31.1
#   output, which refuses an older runtime; %%prep regenerates them from pyatv's
#   own .proto files with Fedora's protoc 3.19.6, so code and runtime match.
#   pyatv uses only generated message classes, no newer protobuf API.
# - zeroconf 0.118.0 (floor 0.129.0). The floor followed a test fixture change
#   (upstream 0da3258: ServiceInfo.properties keys as bytes); the library code
#   pyatv calls exists in 0.118.
# Both floors are lowered to Fedora's versions; pyatv's own test suite runs
# against them in %%check.
%global pypi_name pyatv

Name:           python-pyatv
Version:        0.18.0
Release:        1.luma.1%{?dist}
Summary:        Client library for AirPlay receivers and Apple TV
License:        MIT
URL:            https://github.com/postlund/pyatv
Source0:        https://files.pythonhosted.org/packages/source/p/%{pypi_name}/%{pypi_name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  pyproject-rpm-macros
BuildRequires:  python3-pip
BuildRequires:  python3-setuptools >= 77
BuildRequires:  python3-wheel
BuildRequires:  protobuf-compiler
# Runtime dependencies, imported by %%check.
BuildRequires:  python3-aiohttp
BuildRequires:  python3-chacha20poly1305-reuseable
BuildRequires:  python3-cryptography
BuildRequires:  python3-ifaddr
BuildRequires:  python3-miniaudio
BuildRequires:  python3-protobuf
BuildRequires:  python3-pydantic
BuildRequires:  python3-requests
BuildRequires:  python3-srptools
BuildRequires:  python3-tabulate
BuildRequires:  python3-tinytag
BuildRequires:  python3-zeroconf
# Test suite.
BuildRequires:  python3-pytest
BuildRequires:  python3-pytest-asyncio
BuildRequires:  python3-pytest-httpserver
BuildRequires:  python3-deepdiff
BuildRequires:  python3-pyfakefs

%global _description %{expand:
pyatv is an asyncio client library for Apple TV and AirPlay devices: device
discovery, HomeKit pairing, playing media URLs over AirPlay, streaming audio
over RAOP and AirPlay 2, remote control and now-playing metadata.}

%description %{_description}

%package -n     python3-pyatv
Summary:        %{summary}

%description -n python3-pyatv %{_description}

%prep
%autosetup -n %{pypi_name}-%{version}
protoc --proto_path=. --python_out=. pyatv/protocols/mrp/protobuf/*.proto
grep -L 'Protobuf Python Version' pyatv/protocols/mrp/protobuf/*_pb2.py | wc -l | grep -qx 77
sed -i -e 's/^protobuf==6\.31\.1$/protobuf==3.19.0/' -e 's/^zeroconf==0\.129\.0$/zeroconf==0.118.0/' base_versions.txt
grep -qx 'protobuf==3.19.0' base_versions.txt && grep -qx 'zeroconf==0.118.0' base_versions.txt
# The commands' main() asks for the current event loop outside one, which Python
# 3.14 refuses ("There is no current event loop"); give each a new loop.
sed -i '/^def main():/,/run_until_complete/ s/loop = asyncio\.get_event_loop()/loop = asyncio.new_event_loop()/' \
  pyatv/scripts/atvremote.py pyatv/scripts/atvscript.py pyatv/scripts/atvlog.py pyatv/scripts/atvproxy.py
test "$(grep -c '^    loop = asyncio.new_event_loop()$' pyatv/scripts/atv*.py | awk -F: '{n+=$2} END {print n}')" = 4
# Fedora 44's pytest-asyncio 1.1 no longer provides the event_loop fixture a few
# tests and mocks request; give them one.
cat >> tests/conftest.py <<'EOF'


@pytest.fixture
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()
EOF

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files -l %{pypi_name}

%check
%pyproject_check_import
# The command starts (upstream exits 1 after printing the version).
test "$(%{py3_test_envvars} %{buildroot}%{_bindir}/atvremote --version || :)" = "atvremote %{version}"
# test_zeroconf_service_published asserts zeroconf >= 0.129's bytes property keys
# (upstream 0da3258); 0.118 hands back the registered str key and value unchanged.
%pytest -v -p no:cacheprovider tests \
  --deselect tests/protocols/dmap/test_dmap_pairing.py::test_zeroconf_service_published

%files -n python3-pyatv -f %{pyproject_files}
%doc README.md CHANGES.md
%{_bindir}/atvlog
%{_bindir}/atvproxy
%{_bindir}/atvremote
%{_bindir}/atvscript

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.18.0-1.luma.1
- First package: pyatv 0.18.0, for luma-cast-airplay
- Regenerate the MRP protobuf modules with Fedora's protoc; run on Fedora's
  protobuf 3.19.6 and zeroconf 0.118.0
