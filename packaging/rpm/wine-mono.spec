# SPDX-License-Identifier: Apache-2.0
# Fedora's wine-mono, replaced: it is built with GCC, and
# - its 32-bit runtime (bin/libmono-2.0-x86.dll) needs libgcc_s_dw2-1.dll, which
#   no package brings: no 32-bit .NET program starts, and with it no Squirrel
#   installer (Discord, Slack, GitHub Desktop);
# - wpfgfx_cor3.dll, which draws every WPF window, is an empty shell of 80 KB
#   without MilChannel_BeginCommand, in 32 and in 64 bits.
# The Wine project's own release of the same version has neither fault. Same name,
# so Fedora's wine takes it; that asks for exactly this version, and an image with
# a newer Wine is refused until the version here follows.
# On ARM the same files come with luma-wine (luma-wine-mono).

%global debug_package %{nil}
# Windows libraries, as they were released.
%global __os_install_post %{nil}

Name:           wine-mono
Version:        11.3.0
Release:        1.luma.1%{?dist}
Summary:        .NET Framework programs in Wine
License:        GPL-2.0-or-later AND LGPL-2.1-only AND MIT AND BSD-4-Clause-UC AND MS-PL AND MPL-1.1
URL:            https://gitlab.winehq.org/mono/wine-mono
BuildArch:      noarch
AutoReqProv:    no
BuildRequires:  util-linux

# Built by the Wine project from
# https://dl.winehq.org/wine/wine-mono/11.3.0/wine-mono-11.3.0-src.tar.xz
Source0:        https://dl.winehq.org/wine/wine-mono/%{version}/wine-mono-%{version}-x86.tar.xz
# From the same tag of the project.
Source1:        COPYING

Requires:       wine-filesystem

%description
Wine's own .NET Framework, in place for every program that is written in it.
The release of the Wine project, unpacked.

%prep
%setup -q -c -T
cp %{SOURCE1} .

%build

%install
install -d %{buildroot}%{_datadir}/wine/mono
tar -xf %{SOURCE0} -C %{buildroot}%{_datadir}/wine/mono --no-same-owner
# A library stands in up to three places: one copy.
hardlink -q %{buildroot}%{_datadir}/wine/mono

%check
cd %{buildroot}%{_datadir}/wine/mono/wine-mono-%{version}
test -s support/winemono-support.msi
! grep -qa 'libgcc_s_dw2' bin/libmono-2.0-x86.dll
grep -qa 'MilChannel_BeginCommand' lib/x86/wpfgfx_cor3.dll
grep -qa 'MilChannel_BeginCommand' lib/x86_64/wpfgfx_cor3.dll

%files
%license COPYING
%{_datadir}/wine/mono/

%changelog
* Wed Dec 30 2026 Project Luma <maintainers@projectluma.org> - 11.3.0-1.luma.1
- The Wine project's release: 32-bit .NET programs start, WPF windows are drawn
