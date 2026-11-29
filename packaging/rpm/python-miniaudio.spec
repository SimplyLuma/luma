# SPDX-License-Identifier: Apache-2.0
# miniaudio: cffi bindings of the miniaudio C library and its decoders. pyatv
# decodes files and streams with it for RAOP/AirPlay audio (luma-cast-airplay).
# Fedora 44 ships neither the bindings nor the C library.
# Licence check (1.73 sdist): LICENSE is the MIT text, naming the bindings, the
# miniaudio library and stb_vorbis; PyPI metadata License-Expression: MIT. The
# sdist bundles two C sources, compiled into _miniaudio:
#   miniaudio/miniaudio.h v0.11.26 (David Reid; includes the dr_wav, dr_flac and
#     dr_mp3 decoders): Unlicense OR MIT-0, the choice stated at its end;
#   miniaudio/stb_vorbis.c v1.22 (Sean Barrett): MIT OR Unlicense, stated at its end.
# Nothing else is bundled; the tests' sample media are not installed.
%global pypi_name miniaudio

Name:           python-miniaudio
Version:        1.73
Release:        1.luma.1%{?dist}
Summary:        Python bindings for the miniaudio audio library and decoders
License:        MIT AND (Unlicense OR MIT-0) AND (MIT OR Unlicense)
URL:            https://github.com/irmen/pyminiaudio
Source0:        https://files.pythonhosted.org/packages/source/m/%{pypi_name}/%{pypi_name}-%{version}.tar.gz
ExclusiveArch:  x86_64 aarch64
BuildRequires:  gcc
# build_ffi_module.py probes the C++ compiler for a libatomic need.
BuildRequires:  gcc-c++
BuildRequires:  python3-devel
BuildRequires:  pyproject-rpm-macros
BuildRequires:  python3-pip
BuildRequires:  python3-setuptools
BuildRequires:  python3-wheel
BuildRequires:  python3-cffi >= 1.12.0
BuildRequires:  python3-pytest

%global _description %{expand:
Python bindings, through cffi, for the miniaudio C library: playback, capture
and conversion, and decoding of WAV, FLAC, MP3 and Ogg Vorbis.}

%description %{_description}

%package -n     python3-miniaudio
Summary:        %{summary}
Provides:       bundled(miniaudio) = 0.11.26
Provides:       bundled(stb_vorbis) = 1.22

%description -n python3-miniaudio %{_description}

%prep
%autosetup -n %{pypi_name}-%{version}
# Upstream's -O3 -ffast-math -g1 replace Fedora's optimisation and debug flags.
sed -i 's/compiler_args = \["-g1", "-O3", "-ffast-math"\]/compiler_args = []/' build_ffi_module.py
grep -q '^    compiler_args = \[\]$' build_ffi_module.py

%build
export CFLAGS="%{optflags}"
%pyproject_wheel

%install
%pyproject_install
# Upstream's API-documentation generator (a maintainer tool); only the library is shipped.
rm %{buildroot}%{_bindir}/miniaudio-documentation
%pyproject_save_files -l %{pypi_name} _miniaudio

%check
%pyproject_check_import
%pytest -v tests

%files -n python3-miniaudio -f %{pyproject_files}
%doc README.md

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 1.73-1.luma.1
- First package: miniaudio 1.73, for pyatv
