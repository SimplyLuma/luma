# SPDX-License-Identifier: Apache-2.0
# pycrdt: Python bindings of yrs, the Rust port of the Yjs CRDT. In the
# Platform runtime for live co-editing (Notes). Fedora 44 does not ship it.
%global pypi_name pycrdt

Name:           python-pycrdt
Version:        0.14.13
Release:        1.luma.1%{?dist}
Summary:        Python bindings for Yrs, a Yjs-compatible CRDT
# pycrdt: MIT. Vendored crates (Cargo.lock, %%cargo_license_summary): MIT and
# MIT OR Apache-2.0, plus unicode-ident (Unicode-3.0), r-efi (LGPL-2.1-or-later
# option) and memchr (Unlicense OR MIT). LICENSE.dependencies lists each crate.
License:        MIT AND (Apache-2.0 OR MIT) AND Unicode-3.0 AND (Apache-2.0 OR LGPL-2.1-or-later OR MIT) AND (MIT OR Unlicense)
URL:            https://github.com/y-crdt/pycrdt
ExclusiveArch:  x86_64 aarch64
Source0:        %{pypi_source %{pypi_name}}
# scripts/packages/build-python-pycrdt-source.sh: every crate Cargo.lock names,
# vendored at its locked version and checksum, so the build needs no network.
Source1:        %{pypi_name}-%{version}-vendor.tar.gz
# Fedora 44 has anyio 4.13; upstream awaits a TaskHandle, new in anyio 4.14.
Patch:          0001-provider-run-on-anyio-4.13.patch

BuildRequires:  python3-devel
BuildRequires:  cargo-rpm-macros >= 24
BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  python3dist(pytest)
BuildRequires:  python3dist(trio)
BuildRequires:  python3dist(pydantic)

%global _description %{expand:
pycrdt is a Python library for conflict-free replicated data types (CRDTs)
built on yrs, the Rust port of Yjs. Documents, text, arrays, maps and XML
merge concurrent edits from any number of peers, and exchange updates in the
Yjs binary format.}

%description %{_description}

%package -n     python3-pycrdt
Summary:        %{summary}

%description -n python3-pycrdt %{_description}

%prep
%autosetup -n %{pypi_name}-%{version} -p1 -a1
%cargo_prep -v vendor

%generate_buildrequires
%pyproject_buildrequires

%build
export RUSTFLAGS='%{build_rustflags}'
export MATURIN_PEP517_ARGS='--locked --offline'
%pyproject_wheel
%cargo_license_summary
%{cargo_license} > LICENSE.dependencies
%cargo_vendor_manifest

%install
%pyproject_install
%pyproject_save_files -l %{pypi_name}

%check
%pyproject_check_import
# test_types.py is a mypy typing test (pytest-mypy-testing).
%pytest -v --ignore=tests/test_types.py
# Yrs measures text in UTF-8 bytes: "hé" is 3.
test "$(%{py3_test_envvars} %{python3} -c "import pycrdt; d=pycrdt.Doc(); t=d.get('t', type=pycrdt.Text); t.insert(0,'hé'); print(len(t))")" = 3

%files -n python3-pycrdt -f %{pyproject_files}
%doc README.md
%license LICENSE.dependencies cargo-vendor.txt

%changelog
* Fri Nov 27 2026 Project Luma <maintainers@projectluma.org> - 0.14.13-1.luma.1
- First package: pycrdt 0.14.13 with vendored crates, for the Platform runtime
- Run on Fedora's anyio 4.13
