# SPDX-License-Identifier: Apache-2.0
# tinytag: reads audio file metadata (title, artist, duration). pyatv uses it for
# the metadata of files it streams over RAOP/AirPlay audio (luma-cast-airplay).
# Fedora 44 does not ship it.
# Licence check (2.3.2 sdist): LICENSE is the MIT text and every module carries
# SPDX-License-Identifier: MIT; PyPI classifier: MIT License. LICENSES/CC0-1.0.txt
# covers repository test media, none of which is in the sdist. Pure Python;
# nothing bundled.
%global pypi_name tinytag

Name:           python-%{pypi_name}
Version:        2.3.2
Release:        1.luma.1%{?dist}
Summary:        Read audio file metadata
License:        MIT
URL:            https://github.com/tinytag/tinytag
Source0:        https://files.pythonhosted.org/packages/source/t/%{pypi_name}/%{pypi_name}-%{version}.tar.gz
BuildArch:      noarch
BuildRequires:  python3-devel
BuildRequires:  pyproject-rpm-macros
BuildRequires:  python3-pip
BuildRequires:  python3-flit-core

%global _description %{expand:
tinytag reads tags and properties (title, artist, album, duration, bit rate,
sample rate) of MP3, M4A, WAVE, OGG, FLAC, WMA and AIFF files, in pure Python.}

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
%pyproject_save_files -l %{pypi_name}

%check
%pyproject_check_import
# The sdist carries no tests or media: read back a WAVE file written here.
%{py3_test_envvars} %{python3} - <<'EOF'
import io, struct, tempfile, wave
from tinytag import TinyTag
with tempfile.NamedTemporaryFile(suffix=".wav") as f:
    with wave.open(f.name, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(44100)
        w.writeframes(b"\0\0\0\0" * 44100 * 2)
    tag = TinyTag.get(f.name)
    assert tag.channels == 2 and tag.samplerate == 44100, tag
    assert abs(tag.duration - 2.0) < 0.01, tag.duration
EOF

%files -n python3-%{pypi_name} -f %{pyproject_files}
%doc README.md

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 2.3.2-1.luma.1
- First package: tinytag 2.3.2, for pyatv
