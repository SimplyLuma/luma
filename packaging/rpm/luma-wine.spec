# SPDX-License-Identifier: Apache-2.0
# Wine for ARM computers. Fedora has no aarch64 Wine (rhbz#2339001). Wine itself
# runs natively; only the code of an x86 or x86-64 program is translated, by the
# two libraries of fex-emu-wine. patches/luma-wine/README.md has the reasons.

%global srcver 12.0-rc3
# WINE_MONO_VERSION in dlls/mscoree/mscoree_private.h
%global monover 11.3.0
# The tree of Fedora's x86_64 package, so config/desktop/selinux/luma_wine.cil
# and luma-relay find it in the same place.
%global winelib %{_libdir}/wine-wow64
%global template %{_datadir}/luma-relay/windows-template

%undefine _hardened_build
%undefine _fortify_level
%global _lto_cflags %{nil}
%global debug_package %{nil}
%global __brp_strip_lto %{nil}
%global __brp_llvm_compile_lto_elf %{nil}
%global __brp_strip_static_archive %{nil}
%global __provides_exclude_from ^%{winelib}/.*$
%global __requires_exclude_from ^%{winelib}/wine/.*-windows/.*$

Name:           luma-wine
Version:        12.0~rc3
Release:        1.luma.4%{?dist}
Summary:        Windows programs on ARM computers
License:        LGPL-2.1-or-later
URL:            https://www.winehq.org/
ExclusiveArch:  aarch64

Source0:        https://dl.winehq.org/wine/source/12.0/wine-%{srcver}.tar.xz
Source1:        make-template.py
# The same file luma-relay builds for x86_64.
Source2:        luma-start.c
Source3:        https://dl.winehq.org/wine/wine-mono/%{monover}/wine-mono-%{monover}-x86.tar.xz
Source4:        varargs-exit-thunk.S

Patch1:         0001-luma-relay-native-notifications.patch
Patch2:         0002-arm64ec-fex-support.patch
Patch3:         0003-ntdll-load-the-translator-before-the-first-translated-call.patch
Patch4:         0004-ntdll-bounds-check-RtlIsEcCode.patch
Patch5:         0005-winegcc-pack-the-arm-libraries.patch
Patch6:         0006-appwiz-fetch-the-web-part-without-asking.patch
Patch7:         0007-ntdll-let-chromium-find-the-syscall-functions-on-arm64.patch
Patch8:         0008-powershell-answer-a-question-with-no.patch
Patch9:         0009-win32u-no-border-around-own-title-bars.patch
Patch10:        0010-server-survive-the-end-of-a-console.patch

BuildRequires:  autoconf
BuildRequires:  bison
BuildRequires:  clang
BuildRequires:  flex
BuildRequires:  gcc
BuildRequires:  lld
BuildRequires:  llvm
BuildRequires:  make
BuildRequires:  python3
BuildRequires:  systemd-rpm-macros
BuildRequires:  fex-emu-wine
BuildRequires:  pkgconfig(alsa)
BuildRequires:  cups-devel
BuildRequires:  pkgconfig(dbus-1)
BuildRequires:  pkgconfig(egl)
BuildRequires:  pkgconfig(fontconfig)
BuildRequires:  pkgconfig(freetype2)
BuildRequires:  pkgconfig(gl)
BuildRequires:  pkgconfig(gnutls)
BuildRequires:  pkgconfig(gstreamer-1.0)
BuildRequires:  pkgconfig(gstreamer-audio-1.0)
BuildRequires:  pkgconfig(gstreamer-video-1.0)
BuildRequires:  pkgconfig(krb5)
BuildRequires:  pkgconfig(libpulse)
BuildRequires:  pkgconfig(libudev)
BuildRequires:  pkgconfig(libv4l2)
BuildRequires:  pkgconfig(libpcsclite)
BuildRequires:  pkgconfig(sdl2)
BuildRequires:  pkgconfig(vulkan)
BuildRequires:  pkgconfig(wayland-client)
BuildRequires:  pkgconfig(wayland-egl)
BuildRequires:  pkgconfig(x11)
BuildRequires:  pkgconfig(xcomposite)
BuildRequires:  pkgconfig(xcursor)
BuildRequires:  pkgconfig(xext)
BuildRequires:  pkgconfig(xfixes)
BuildRequires:  pkgconfig(xi)
BuildRequires:  pkgconfig(xinerama)
BuildRequires:  pkgconfig(xkbcommon)
BuildRequires:  pkgconfig(xkbregistry)
BuildRequires:  pkgconfig(xrandr)
BuildRequires:  pkgconfig(xrender)
BuildRequires:  pkgconfig(xxf86vm)

# Wine opens these with dlopen.
Requires:       cups-libs
Requires:       fontconfig
Requires:       freetype
Requires:       gnutls
Requires:       krb5-libs
Requires:       libwayland-client
Requires:       libX11
Requires:       libXcomposite
Requires:       libXcursor
Requires:       libXext
Requires:       libXfixes
Requires:       libXi
Requires:       libXinerama
Requires:       libXrandr
Requires:       libXrender
Requires:       mesa-libEGL
Requires:       mesa-libGL
Requires:       vulkan-loader
Requires:       fex-emu-wine
# Metric-compatible stand-ins for Arial, Times New Roman and Courier New.
Requires:       liberation-mono-fonts
Requires:       liberation-sans-fonts
Requires:       liberation-serif-fonts

Provides:       wine-core = %{version}-%{release}
Conflicts:      wine-core%{?_isa} < %{version}
Provides:       bundled(faudio)
Provides:       bundled(vkd3d)
Provides:       bundled(mpg123)

%description
Runs Windows programs for ARM64 as they are, and those for x86 and x86-64 with
only their own code translated. No binfmt rule, no menu entries: Luma Relay
opens programs and keeps each in its own environment, which it copies from the
prepared one in this package.

%package mono
Summary:        .NET Framework programs in Wine
# As Fedora's wine-mono, which exists for x86_64 only.
License:        GPL-2.0-or-later AND LGPL-2.1-only AND MIT AND BSD-4-Clause-UC AND MS-PL AND MPL-1.1
URL:            https://gitlab.winehq.org/mono/wine-mono
BuildArch:      noarch
Requires:       luma-wine
Provides:       bundled(wine-mono) = %{monover}

%description mono
Wine's own .NET Framework, in place for every program that is written in it.
The release of the Wine project, unpacked.

%prep
%autosetup -p1 -n wine-%{srcver}

%build
# clang builds the Windows half and knows none of Fedora's gcc flags; the Unix
# half keeps -O2 and drops what breaks Wine's signal and call code.
export CFLAGS="-O2 -pipe -fno-omit-frame-pointer"
export CROSSCFLAGS="-O2 -pipe"
export LDFLAGS=""
# No symbol tables: a quarter of the size.
export CROSSLDFLAGS="-s"
unset CXXFLAGS
autoreconf -f
%{_configure} \
  --prefix=%{_prefix} --bindir=%{_bindir} --libdir=%{winelib} \
  --datadir=%{_datadir} --mandir=%{_mandir} --sysconfdir=%{_sysconfdir}/wine \
  --enable-archs=arm64ec,aarch64,i386 --with-mingw=clang \
  --disable-tests \
  --with-alsa --with-cups --with-dbus --with-fontconfig --with-freetype \
  --with-gnutls --with-gstreamer --with-krb5 --with-opengl --with-pulse \
  --with-sdl --with-udev --with-v4l2 --with-vulkan --with-wayland --with-x \
  --without-capi --without-ffmpeg --without-gphoto --without-opencl \
  --without-oss --without-pcap --without-sane --without-usb
# In place of clang's, in every ARM64EC library; "make" is told because
# configure's own tests couldn't link it.
clang --target=arm64ec-windows -c -o varargs-exit-thunk.o %{SOURCE4}
%make_build arm64ec_LDFLAGS="$(sed -n 's/^arm64ec_LDFLAGS = //p' Makefile) $PWD/varargs-exit-thunk.o"
# Starts a program as an ordinary user instead of as an administrator.
clang --target=aarch64-windows -Os -Wall -Werror -DUNICODE -fuse-ld=lld -nostdlib \
  -fshort-wchar -Iinclude/msvcrt -Iinclude %{SOURCE2} -o luma-start.exe \
  -Wl,/entry:start -Wl,/subsystem:windows \
  dlls/kernel32/aarch64-windows/libkernel32.a dlls/advapi32/aarch64-windows/libadvapi32.a

%install
%make_build install-lib DESTDIR=%{buildroot} LDCONFIG=/bin/true UPDATE_DESKTOP_DATABASE=/bin/true

# A person opens programs in Luma; only what luma-relay calls stays in PATH.
find %{buildroot}%{_bindir} -mindepth 1 \
  ! -name wine ! -name wineserver ! -name wineboot -delete
rm -rf %{buildroot}%{_datadir}/applications %{buildroot}%{_mandir}
# Import libraries and 16-bit helpers nobody can run on ARM.
find %{buildroot}%{winelib} -name '*.a' -delete

install -D -m 0644 luma-start.exe %{buildroot}%{_datadir}/luma-relay/windows/luma-start-arm64.exe

# Fedora's ntsync-autoload comes with its x86_64 Wine. A kernel without it is fine.
install -d %{buildroot}%{_modulesloaddir}
echo ntsync >%{buildroot}%{_modulesloaddir}/luma-wine-ntsync.conf

install -d %{buildroot}%{_datadir}/wine/mono
tar -xf %{SOURCE3} -C %{buildroot}%{_datadir}/wine/mono --no-same-owner

# The environment every program starts from.
python3 -I %{SOURCE1} %{buildroot} %{template} %{winelib}/wine

%check
test -s %{buildroot}%{template}/system.reg
grep -qF 'WINE_MONO_VERSION "%{monover}"' dlls/mscoree/mscoree_private.h
test -f %{buildroot}%{winelib}/wine/aarch64-windows/luma_relay.dll
test -f %{buildroot}%{winelib}/wine/i386-windows/luma_relay.dll
test -f %{buildroot}%{winelib}/wine/aarch64-unix/luma_relay.so

%files
%license LICENSE COPYING.LIB
%doc AUTHORS README.md
%{_bindir}/wine
%{_bindir}/wineserver
%{_bindir}/wineboot
%{winelib}/
%{_modulesloaddir}/luma-wine-ntsync.conf
%{_datadir}/wine/
%exclude %{_datadir}/wine/mono
%dir %{_datadir}/luma-relay
%dir %{_datadir}/luma-relay/windows
%{_datadir}/luma-relay/windows/luma-start-arm64.exe
%{template}/

%files mono
%{_datadir}/wine/mono/

%changelog
* Wed Dec 30 2026 Project Luma <maintainers@projectluma.org> - 12.0~rc3-1.luma.4
- A second program in the same session opens: the first call of a function with
  any number of arguments passes them on correctly to x86-64 code
- The Wine server no longer crashes when a program ends its own console

* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 12.0~rc3-1.luma.4
- Installers of Electron programs get past asking PowerShell
- No white edge around windows with their own title bar

* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 12.0~rc3-1.luma.2
- Programs built on Chromium (Electron) open, with their own sandbox

* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 12.0~rc3-1.luma.1
- Wine for aarch64: ARM64 programs natively, x86 and x86-64 ones translated
