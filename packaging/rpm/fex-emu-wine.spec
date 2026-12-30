# SPDX-License-Identifier: Apache-2.0
# FEX as the two libraries Wine loads to translate a program's own code. Fedora's
# fex-emu does not build them: they need a compiler for ARM64EC with a C++
# library, which Fedora does not have. FEX names the one used here
# (https://wiki.fex-emu.com/index.php/Development:ARM64EC).

%global winelib %{_libdir}/wine-wow64
%global toolchain llvm-mingw-20250920-ucrt-ubuntu-22.04-aarch64
%undefine _hardened_build
%undefine _auto_set_build_flags
%global debug_package %{nil}
%global __provides_exclude_from ^%{winelib}/.*$
%global __brp_strip_lto %{nil}
%global __brp_strip_static_archive %{nil}

Name:           fex-emu-wine
Version:        2612.1
Release:        1.luma.1%{?dist}
Summary:        Translates x86 and x86-64 Windows programs on ARM, for Wine
License:        MIT AND BSD-3-Clause AND BSD-2-Clause AND BSL-1.0 AND 0BSD AND Apache-2.0
URL:            https://fex-emu.com
ExclusiveArch:  aarch64

Source0:        https://github.com/FEX-Emu/FEX/archive/refs/tags/FEX-%{version}.tar.gz
Source1:        https://github.com/bylaws/llvm-mingw/releases/download/20250920/%{toolchain}.tar.xz
# FEX's submodules at the commits this release records.
Source10:       https://github.com/fmtlib/fmt/archive/c07e2aa4b130b4fd359a1c6455a5201b17af01fa.tar.gz#/fmt.tar.gz
Source11:       https://github.com/ericniebler/range-v3/archive/ca1388fb9da8e69314dda222dc7b139ca84e092f.tar.gz#/range-v3.tar.gz
Source12:       https://github.com/FEX-Emu/rpmalloc/archive/ed227446afce6ff505b312bae1e10a3daaeeea39.tar.gz#/rpmalloc.tar.gz
Source13:       https://github.com/martinus/unordered_dense/archive/3234af2c03549bc85656bfd3a86993bf1cd8aef1.tar.gz#/unordered_dense.tar.gz
Source14:       https://github.com/FEX-Emu/vixl/archive/6561d40650885ad24fbd0aa0cdb20ccb4808d444.tar.gz#/vixl.tar.gz
Source15:       https://github.com/Cyan4973/xxHash/archive/e626a72bc2321cd320e953a0ccf1584cad60f363.tar.gz#/xxhash.tar.gz
Source16:       https://github.com/zyantific/zydis/archive/9bfadd6a55fc92dbd37fa3ba089bf8b36622df4f.tar.gz#/zydis.tar.gz
Source17:       https://github.com/wolfpld/tracy/archive/650c98ece70da9e155e7ba1c2b3ee16004aae118.tar.gz#/tracy.tar.gz
Source18:       https://github.com/Sonicadvance1/cpp-optparse/archive/9f94388a339fcbb0bc95c17768eb786c85988f6e.tar.gz#/cpp-optparse.tar.gz

BuildRequires:  clang
BuildRequires:  cmake
BuildRequires:  git-core
BuildRequires:  lld
BuildRequires:  llvm
BuildRequires:  ninja-build
BuildRequires:  python3
BuildRequires:  python3-setuptools
Provides:       bundled(cpp-optparse)
Provides:       bundled(fmt)
Provides:       bundled(range-v3)
Provides:       bundled(rpmalloc)
Provides:       bundled(unordered_dense)
Provides:       bundled(vixl)
Provides:       bundled(xxhash)

%description
libarm64ecfex.dll (x86-64) and libwow64fex.dll (x86). Wine loads them into the
process of a program that needs them. No daemon, no root file system and no
binfmt rule.

%prep
%setup -q -n FEX-FEX-%{version} -a 1
for name in fmt range-v3 rpmalloc unordered_dense vixl xxhash zydis tracy; do
  mkdir -p External/$name
  tar -xf %{_sourcedir}/$name.tar.gz --strip-components=1 -C External/$name
done
tar -xf %{_sourcedir}/cpp-optparse.tar.gz --strip-components=1 -C Source/Common/cpp-optparse

%build
export PATH="$PWD/%{toolchain}/bin:$PATH"
export CFLAGS="-O3 -pipe" CXXFLAGS="-O3 -pipe" LDFLAGS=
build_dll() { # folder, compiler
  cmake -GNinja -S . -B "$1" -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_TOOLCHAIN_FILE="$PWD/Data/CMake/toolchain_mingw.cmake" \
    -DCMAKE_INSTALL_PREFIX=%{_prefix} \
    -DCMAKE_INSTALL_LIBDIR=%{winelib}/wine/aarch64-windows \
    -DMINGW_TRIPLE="$2" -DENABLE_LTO=False -DTUNE_CPU=none -DBUILD_TESTING=False \
    -DENABLE_JEMALLOC_GLIBC_ALLOC=False -DCMAKE_POLICY_VERSION_MINIMUM=3.5
  cmake --build "$1"
}
build_dll build-arm64ec arm64ec-w64-mingw32
build_dll build-wow64 aarch64-w64-mingw32
cmake -GNinja -S Source/Windows/UnixLib -B build-unix \
  -DCMAKE_C_COMPILER=/usr/bin/clang -DCMAKE_CXX_COMPILER=/usr/bin/clang++ \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=%{_prefix} \
  -DCMAKE_INSTALL_LIBDIR=%{winelib}/wine/aarch64-unix
cmake --build build-unix

%install
for build in build-arm64ec build-wow64 build-unix; do
  DESTDIR=%{buildroot} cmake --install $build
done
rm -rf %{buildroot}%{_includedir} %{buildroot}%{_datadir} %{buildroot}%{_bindir}
for dll in libarm64ecfex libwow64fex; do
  %{toolchain}/bin/llvm-strip --strip-debug %{buildroot}%{winelib}/wine/aarch64-windows/$dll.dll
done

%files
%license LICENSE
%dir %{winelib}
%dir %{winelib}/wine
%dir %{winelib}/wine/aarch64-windows
%dir %{winelib}/wine/aarch64-unix
%{winelib}/wine/aarch64-windows/libarm64ecfex.dll
%{winelib}/wine/aarch64-windows/libwow64fex.dll
%{winelib}/wine/aarch64-unix/libarm64ecfex.so
%{winelib}/wine/aarch64-unix/libwow64fex.so

%changelog
* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 2612.1-1.luma.1
- FEX as Wine's translator for x86 and x86-64 programs
