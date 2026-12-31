# SPDX-License-Identifier: Apache-2.0

Name:           luma-hold
Version:        0.1.0
Release:        1.luma.3%{?dist}
Summary:        Changes the desktop while apps stay open
License:        Apache-2.0 AND MIT AND (MIT OR Apache-2.0)
URL:            https://projectluma.org
Source0:        luma-hold.tar.gz
Source1:        luma-hold-vendor.tar.gz
Source2:        LICENSE.md

ExclusiveArch:  x86_64 aarch64
BuildRequires:  cargo-rpm-macros
BuildRequires:  systemd-rpm-macros
Requires:       gnome-shell
Requires:       acl
Requires:       xwayland-satellite >= 0.8.3

%description
A small process between the apps and the desktop. It holds the apps'
connections while one desktop takes the place of another (Prairie, KDE
Plasma, GNOME, Hyprland, COSMIC) or starts anew after a fault. Used only by a
person who chose another desktop in Mods, from that sign-in on; nothing of it
runs for anybody else. The protocol files in proto/ are MIT, from Wayland and
wayland-protocols.

%prep
%autosetup -n luma-hold -a1
install -m 0644 %{SOURCE2} LICENSE.md
%cargo_prep -v vendor

%build
%cargo_build

%install
sh pkg/install-files %{buildroot} target/rpm

%check
# many of these tests have clocks in them: few at a time, and a busy build machine gets a second try
export RUST_TEST_THREADS=4
suite() {
%cargo_test
}
suite || { sleep 15; suite; }
sh tests/switch.sh

%preun
%systemd_preun luma-swapd.service

%postun
# the controller goes on under a session that runs; the hold itself is exchanged at the next sign-in, or with "swapd renew"
%systemd_postun_with_restart luma-swapd.service

%files
%defattr(-,root,root,0755)
%license LICENSE.md
%{_bindir}/luma-hold
%{_libexecdir}/luma-swap/
%{_unitdir}/luma-swapd.service
%{_unitdir}/luma-hold@.service
%{_unitdir}/luma-hold@.socket
%{_unitdir}/luma-hold-on@.service
%{_unitdir}/luma-hold-off@.service
%{_unitdir}/multi-user.target.wants/luma-swapd.service
%{_prefix}/lib/pam.d/luma-desktop
%{_datadir}/luma/hold/
%{_datadir}/luma/desktops/
%dir %{_prefix}/lib/luma-mod-gnome
%{_prefix}/lib/luma-mod-gnome/share/
%{_datadir}/gnome-shell/modes/luma-swap.json
%{_datadir}/gnome-shell/extensions/luma-swap@simplyluma.com/

%changelog
* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First version
