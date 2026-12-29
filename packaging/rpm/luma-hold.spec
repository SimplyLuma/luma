# SPDX-License-Identifier: Apache-2.0

# a test build with all five desktops: rpmbuild --with desktops
%bcond desktops 0

Name:           luma-hold
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Keeps apps open when the desktop ends
License:        Apache-2.0 AND MIT
URL:            https://projectluma.org
Source0:        luma-hold.tar.gz
Source1:        luma-hold-vendor.tar.gz
Source2:        LICENSE.md

ExclusiveArch:  x86_64 aarch64
BuildRequires:  cargo-rpm-macros
BuildRequires:  systemd-rpm-macros
Requires:       gnome-shell
Requires:       xwayland-satellite

%description
A small process between the apps and the desktop. It holds the apps'
connections and gives them to the desktop again when that had to start
anew, so a fault of the desktop closes no app. Off until a person turns it
on with "luma-hold on"; nothing of it runs before that. The protocol files
in proto/ are MIT, from Wayland and wayland-protocols.

%prep
%autosetup -n luma-hold -a1
cp %{SOURCE2} LICENSE.md
%cargo_prep -v vendor

%build
%cargo_build

%install
sh pkg/install-files %{buildroot} target/rpm %{?with_desktops:all}

%check
%cargo_test
sh tests/switch.sh

%preun
%systemd_preun luma-swapd.service

%postun
# the controller goes on under a session that runs; the hold itself is exchanged at the next sign-in, or with "swapd renew"
%systemd_postun_with_restart luma-swapd.service

%files
%license LICENSE.md
%{_bindir}/luma-hold
%{_libexecdir}/luma-swap/
%{_unitdir}/luma-swapd.service
%{_unitdir}/luma-hold@.service
%{_unitdir}/luma-hold@.socket
%{_prefix}/lib/pam.d/luma-desktop
%{_datadir}/luma/hold/
%{_datadir}/luma/desktops/
%if %{with desktops}
%{_prefix}/lib/luma-mod-gnome/share/gnome-shell/modes/luma-swap.json
%endif
%{_datadir}/gnome-shell/modes/luma-swap.json
%{_datadir}/gnome-shell/extensions/luma-swap@simplyluma.com/

%changelog
* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First version, off by default
