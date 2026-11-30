# SPDX-License-Identifier: Apache-2.0
Name:           luma-nearby-hand
Version:        0.2.0
Release:        1.luma.1%{?dist}
Summary:        Hand/1 nearby sharing for Luma Nearby
License:        Apache-2.0
URL:            https://projectluma.org
BuildArch:      noarch
Source0:        %{name}.tar.gz
Source1:        LICENSE.md
BuildRequires:  python3
BuildRequires:  python3-pytest
BuildRequires:  python3dist(cryptography)
BuildRequires:  python3-gobject-base
BuildRequires:  dbus-daemon
BuildRequires:  systemd-rpm-macros
BuildRequires:  firewalld-filesystem
Requires:       python3
Requires:       python3dist(cryptography)
Requires:       python3-gobject-base
Requires:       systemd
Requires:       firewalld-filesystem
Recommends:     luma-nearby-bridge-localsend
Recommends:     luma-nearby-bridge-quickshare

%description
Reference implementation of Hand/1, Luma's open nearby sharing protocol:
offers, accept/decline/block, resumable transfers with integrity checks,
receipts, reach levels and one-time codes. The luma-nearby-hand user service
serves org.projectluma.Nearby1.Hand for the Shell and the share sheet on the
stand-in transport and runs the Quick Share and LocalSend bridges as reach
allows. At Nobody it neither announces nor accepts sessions.

%prep
%setup -q -n luma-nearby-hand
cp %{SOURCE1} LICENSE.md

%build

%install
install -d %{buildroot}%{_datadir}/luma-nearby-hand/luma_nearby_hand
install -m 0644 luma_nearby_hand/*.py %{buildroot}%{_datadir}/luma-nearby-hand/luma_nearby_hand/
install -D -m 0755 bin/luma-nearby-hand %{buildroot}%{_bindir}/luma-nearby-hand
install -D -m 0644 data/dbus/org.projectluma.Nearby1.Hand.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.Nearby1.Hand.xml
install -D -m 0644 data/luma-nearby-hand.service %{buildroot}%{_userunitdir}/luma-nearby-hand.service
install -D -m 0644 data/85-luma-nearby-hand.preset %{buildroot}%{_userpresetdir}/85-luma-nearby-hand.preset
install -D -m 0644 data/org.projectluma.Nearby1.Hand.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Nearby1.Hand.service
install -D -m 0644 data/firewalld/luma-nearby.xml %{buildroot}%{_prefix}/lib/firewalld/services/luma-nearby.xml

%check
%{__python3} -m pytest -q -p no:cacheprovider tests

%post
systemctl --no-reload --global preset luma-nearby-hand.service >/dev/null 2>&1 || :
# Open Nearby in the default zone once, on first install (image build or package install);
# a person's later zone changes are kept.
if [ "$1" -eq 1 ] && command -v firewall-offline-cmd >/dev/null 2>&1; then
  firewall-offline-cmd --add-service=luma-nearby >/dev/null 2>&1 || :
  %{?firewalld_reload}
fi

%files
%license LICENSE.md
%doc README.md
%{_bindir}/luma-nearby-hand
%{_datadir}/luma-nearby-hand
%{_datadir}/dbus-1/interfaces/org.projectluma.Nearby1.Hand.xml
%{_datadir}/dbus-1/services/org.projectluma.Nearby1.Hand.service
%{_userunitdir}/luma-nearby-hand.service
%{_userpresetdir}/85-luma-nearby-hand.preset
%{_prefix}/lib/firewalld/services/luma-nearby.xml

%changelog
* Mon Nov 30 2026 Project Luma <maintainers@projectluma.org> - 0.2.0-@RELEASE@
- firewalld service luma-nearby, added to the default zone on first install

* Mon Nov 30 2026 Project Luma <maintainers@projectluma.org> - 0.2.0-1.luma.1
- luma-nearby-hand daemon serves org.projectluma.Nearby1.Hand (user unit, session start)
- Bridge/1 supervisor for the Quick Share and LocalSend bridges; one merged peer list

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- Hand/1 reference implementation and stand-in transport.
