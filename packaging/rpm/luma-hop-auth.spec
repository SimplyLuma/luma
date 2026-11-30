# SPDX-License-Identifier: Apache-2.0

Name:           luma-hop-auth
Version:        0.1.0
Release:        1.luma.2%{?dist}
Summary:        Password check, unlock and sign-in for Luma Hop
License:        Apache-2.0
URL:            https://projectluma.org/hop
Source0:        luma-hop-auth.tar.gz
Source1:        LICENSE.md

BuildArch:      noarch
BuildRequires:  meson >= 1.3
BuildRequires:  ninja-build
BuildRequires:  python3-devel >= 3.11
BuildRequires:  python3-gobject-base
BuildRequires:  systemd-rpm-macros
BuildRequires:  pam
%selinux_requires_min
Requires:       python3 >= 3.11
Requires:       python3-gobject-base
Requires:       pam
Requires:       polkit
# Signing in from the login screen uses org.projectluma.GdmHop1 (patches/gdm 0004).
Requires:       gdm >= 1:50.3-1.luma.4

%description
Luma Hop lets a person view and control one of their own machines from
another. This service runs on the machine being reached: it checks the
account password with PAM (its own luma-hop stack), applies Hop's lockout,
unlocks a locked session through logind or signs the person in through GDM,
locks it again when the Hop session ends, and keeps an audit log. The Hop
host asks it over a local socket; Settings uses org.projectluma.HopAuth1.
Passwords are never logged or stored (docs/hop/security.md).

%prep
%autosetup -n luma-hop-auth
cp %{SOURCE1} LICENSE.md

%build
%meson
%meson_build

%install
%meson_install
# The socket answers "off" until Hop is turned on; it is local and limited to the luma-hop group.
install -d %{buildroot}%{_unitdir}/sockets.target.wants
ln -s ../luma-hop-auth.socket %{buildroot}%{_unitdir}/sockets.target.wants/luma-hop-auth.socket

%check
PYTHONPATH=$PWD %{python3} -m unittest discover -s tests -p "test_*.py" -v

%post
# dbus-broker and GDM receive the sign-in password pipe (data/luma_hop_auth.cil).
%selinux_modules_install -s targeted %{_datadir}/selinux/packages/luma_hop_auth.cil

%postun
%selinux_modules_uninstall -s targeted luma_hop_auth

%files
%license LICENSE.md
%{_libexecdir}/luma-hop-auth
%{python3_sitelib}/luma_hop_auth/
%{_unitdir}/luma-hop-auth.service
%{_unitdir}/luma-hop-auth.socket
%{_unitdir}/sockets.target.wants/luma-hop-auth.socket
%{_sysusersdir}/luma-hop.conf
%{_datadir}/dbus-1/system-services/org.projectluma.HopAuth1.service
%{_datadir}/dbus-1/system.d/org.projectluma.HopAuth1.conf
%{_datadir}/polkit-1/actions/org.projectluma.hop.policy
%config(noreplace) %{_sysconfdir}/pam.d/luma-hop
%{_datadir}/selinux/packages/luma_hop_auth.cil

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- Password check, lockout, unlock, sign-in and audit for Luma Hop
