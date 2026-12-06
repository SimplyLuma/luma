# SPDX-License-Identifier: Apache-2.0
# Luma approvals (src/luma-approvals): join, Beam, Nearby and pairing approvals in sessions whose shell has no Luma
# approval cards. Inert in the GNOME session (its unit's ExecCondition skips it there).
Name:           luma-approvals
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Approve joins, Beams and Nearby sends in sessions without Luma's shell
License:        Apache-2.0
URL:            https://gitlab.com/simplyluma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-approvals.sh: src/luma-approvals with the licence text.
Source0:        luma-approvals.tar.gz

BuildRequires:  gcc
BuildRequires:  meson >= 1.3
BuildRequires:  ninja-build
BuildRequires:  python3-devel >= 3.11
BuildRequires:  systemd-rpm-macros
# %%check: the GNOME guard runs the real helper's format through bash.
BuildRequires:  bash
Requires:       python3 >= 3.11
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
# LumaUI parts (luma_appkit) for the sheet.
Requires:       luma-developer-platform >= 0.1.0-1.luma.123
# The services whose approvals it shows, from the releases that admit its Approvers= identity.
Requires:       luma-connect-sync >= 0.2.1-@RELEASE:luma-connect-sync@
Requires:       luma-nearbyd >= 0.1.0-@RELEASE:luma-nearbyd@
Requires:       systemd >= 256

%description
GNOME Shell shows a card when another device asks to join your Luma Connect
account, when a device wants to Beam to this screen, when someone sends you
something over Nearby, and while this device shows a pairing code. In a
session whose shell is not GNOME Shell (a desktop Mod such as Plasma) nothing
would show them: joins and pairings could not be approved and Beams would
time out. luma-approvals shows the same requests one at a time in an ordinary
LumaUI window and answers them through the same methods. It never runs in the
GNOME session.

%prep
%autosetup -n luma-approvals

%build
%meson
%meson_build

%install
%meson_install

%check
%meson_test
# The program the approver identity names is the embedded launcher, never a script.
test "$(head -c 4 %{buildroot}%{_libexecdir}/luma-approvals | od -An -c | tr -d ' ')" = '177ELF'
grep -qx 'Approvers=%{_libexecdir}/luma-approvals' %{buildroot}%{_prefix}/lib/luma-os/session-shells.d/luma-approvals.conf
! grep -q '^Executables=\|^Desktops=' %{buildroot}%{_prefix}/lib/luma-os/session-shells.d/luma-approvals.conf
grep -qx 'ExecCondition=%{_libexecdir}/luma-approvals --check-session' %{buildroot}%{_userunitdir}/luma-approvals.service
# Outside a session that needs it (here: no session provider at all) the check says "not needed" (exit 1).
rc=0
env -i PATH=/usr/bin PYTHONPATH=%{buildroot}%{python3_sitelib} %{python3} -m luma_approvals --check-session || rc=$?
test "$rc" -eq 1

%post
systemctl --no-reload --global preset luma-approvals.service >/dev/null 2>&1 || :

%files
%license LICENSE.md
%{_docdir}/luma-approvals/
%{_libexecdir}/luma-approvals
%{python3_sitelib}/luma_approvals/
%{_userunitdir}/luma-approvals.service
%{_userpresetdir}/85-luma-approvals.preset
%dir %{_prefix}/lib/luma-os
%dir %{_prefix}/lib/luma-os/session-shells.d
%{_prefix}/lib/luma-os/session-shells.d/luma-approvals.conf

%changelog
* Sat Dec 05 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- luma-approvals: join, Beam, Nearby offer and pairing approvals for sessions
  whose shell has no Luma approval cards; approver identity in
  /usr/lib/luma-os/session-shells.d/luma-approvals.conf
