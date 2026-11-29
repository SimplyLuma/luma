# SPDX-License-Identifier: Apache-2.0
# chacha20poly1305-reuseable: re-exports cryptography's ChaCha20Poly1305 AEAD
# under the name pyatv imports for its encrypted HAP/AirPlay channels
# (luma-cast-airplay). Fedora 44 does not ship it.
# Licence check (0.13.2 sdist): LICENSE holds the BSD 3-clause and Apache 2.0
# texts and the module header says it is dual licensed; PyPI metadata License:
# Apache-2.0 OR BSD-3-Clause (its "Other/Proprietary License" classifier is a
# packaging slip upstream; the licence field, files and headers agree). Pure
# Python; nothing bundled. The cipher itself is cryptography's.
%global pypi_name chacha20poly1305-reuseable
%global module_name chacha20poly1305_reuseable

Name:           python-chacha20poly1305-reuseable
Version:        0.13.2
Release:        1.luma.1%{?dist}
Summary:        Reusable ChaCha20Poly1305 AEAD for asyncio
License:        Apache-2.0 OR BSD-3-Clause
URL:            https://github.com/bdraco/chacha20poly1305-reuseable
Source0:        https://files.pythonhosted.org/packages/source/c/%{pypi_name}/%{module_name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  pyproject-rpm-macros
BuildRequires:  python3-pip
BuildRequires:  python3-setuptools
BuildRequires:  python3-wheel
BuildRequires:  python3-poetry-core
BuildRequires:  python3-cryptography >= 43.0.0

%global _description %{expand:
chacha20poly1305-reuseable provides a ChaCha20Poly1305 AEAD object that can be
reused across asyncio tasks. It is cryptography's ChaCha20Poly1305.}

%description %{_description}

%package -n     python3-chacha20poly1305-reuseable
Summary:        %{summary}

%description -n python3-chacha20poly1305-reuseable %{_description}

%prep
%autosetup -n %{module_name}-%{version}

%build
%pyproject_wheel

%install
%pyproject_install
%pyproject_save_files -l %{module_name}

%check
%pyproject_check_import
# The sdist carries no tests: RFC 8439 section 2.8.2 AEAD test vector.
%{py3_test_envvars} %{python3} - <<'EOF'
from chacha20poly1305_reuseable import ChaCha20Poly1305Reusable
key = bytes(range(0x80, 0xa0))
nonce = bytes.fromhex("070000004041424344454647")
aad = bytes.fromhex("50515253c0c1c2c3c4c5c6c7")
text = (b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip "
        b"for the future, sunscreen would be it.")
sealed = ChaCha20Poly1305Reusable(key).encrypt(nonce, text, aad)
assert sealed[-16:].hex() == "1ae10b594f09e26a7e902ecbd0600691", sealed[-16:].hex()
assert ChaCha20Poly1305Reusable(key).decrypt(nonce, sealed, aad) == text
EOF

%files -n python3-chacha20poly1305-reuseable -f %{pyproject_files}
%doc README.md

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.13.2-1.luma.1
- First package: chacha20poly1305-reuseable 0.13.2, for pyatv
