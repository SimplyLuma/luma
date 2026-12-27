# SPDX-License-Identifier: Apache-2.0
#
# What the image needs of Viola: its command, its identity and the service that
# gives the signed browser a private display. The browser itself, engine
# included, is the com.rhyme.viola Flatpak; that is built from the same sources
# and the admitted engine archive (packaging/viola/flatpak-source.py), not from
# an RPM.
Name:           luma-viola-host
Version:        0.2.10
# The number after .luma. continues the native host releases (…native58): the
# Flatpak's min-host-viola is compared with it.
Release:        1.luma.59%{?dist}
Summary:        Command, identity and display service of the Viola browser
License:        GPL-3.0-only AND Apache-2.0
URL:            https://github.com/SimplyLuma/luma
BuildArch:      noarch
Source0:        luma-viola-host.tar.gz

BuildRequires:  desktop-file-utils
BuildRequires:  python3
BuildRequires:  systemd-rpm-macros
Requires:       python3
Requires:       python3-gobject
Requires:       luma-developer-platform
Requires:       luma-application-installer
Requires:       flatpak
Requires:       mutter
Requires:       dbus-broker
Requires:       systemd
Requires:       xdg-utils
# Web pages find these through the sandbox's view of the system's fonts.
Requires:       liberation-fonts
Provides:       viola-browser = %{version}-%{release}
# The package that carried a second copy of the browser's engine.
Obsoletes:      viola-browser-stable < 152

%description
The viola-browser command, launcher identity and icons of Viola, Luma's web
browser, and org.projectluma.ViolaHost1, which gives the signed browser its
private display. The browser is a signed Flatpak.

%prep
%autosetup -n luma-viola-host

%build

%install
install -Dm 0755 host/bin/viola-browser %{buildroot}%{_libexecdir}/luma-app-launchers/viola-browser
install -d %{buildroot}%{_bindir}
ln -s %{_libexecdir}/luma-app-launch %{buildroot}%{_bindir}/viola-browser
install -d %{buildroot}%{_datadir}/%{name}
install -m 0644 service/*.py %{buildroot}%{_datadir}/%{name}/
install -Dm 0644 host/data/org.projectluma.ViolaHost1.service \
  %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.ViolaHost1.service
# Flatpak mounts xdg-run/luma-viola read-only only if the parent exists already.
# Normal user tmpfiles creates it before dbus.socket allows first activation.
install -Dm 0644 package/luma-viola-user.conf %{buildroot}%{_user_tmpfilesdir}/luma-viola.conf
install -Dm 0644 package/luma-viola-dbus-socket.conf \
  %{buildroot}%{_userunitdir}/dbus.socket.d/50-luma-viola-runtime.conf
desktop-file-install --dir=%{buildroot}%{_datadir}/applications \
  package/viola-browser.desktop package/com.rhyme.viola.desktop host/data/luma-web-links.desktop
for size in 16 24 32 48 64 128 256 512 1024; do
  icons=%{buildroot}%{_datadir}/icons/hicolor/${size}x${size}/apps
  install -Dm 0644 icons/viola-$size.png "$icons/viola-browser.png"
  ln -s viola-browser.png "$icons/com.rhyme.viola.png"
  ln -s viola-browser.png "$icons/com.rhyme.viola.browser.png"
done
icons=%{buildroot}%{_datadir}/icons/hicolor/scalable/apps
install -Dm 0644 icons/viola.svg "$icons/viola-browser.svg"
for name in com.rhyme.viola com.rhyme.viola.browser org.projectluma.Viola.NativeIntegration; do
  ln -s viola-browser.svg "$icons/$name.svg"
done

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/*.desktop
grep -qx 'NoDisplay=true' %{buildroot}%{_datadir}/applications/com.rhyme.viola.desktop
# No engine, and nothing that would start one.
test ! -e %{buildroot}/opt
! grep -rl '/opt/viola' %{buildroot}
# Everything the service imports from its own folder is there.
python3 - %{buildroot}%{_datadir}/%{name} service-all <<'PY'
import ast, pathlib, sys
here, everything = map(pathlib.Path, sys.argv[1:])
names = {path.stem for path in everything.glob('*.py')}
for path in here.glob('*.py'):
    for node in ast.walk(ast.parse(path.read_text())):
        wanted = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module] if isinstance(node, ast.ImportFrom) else []
        for name in wanted:
            top = (name or '').split('.')[0]
            assert top not in names or (here / f'{top}.py').is_file(), f'{path.name} needs {top}'
PY
rm -rf %{buildroot}%{_datadir}/%{name}/__pycache__

%files
%license LICENSE.md COPYING.GPL-3.0
%{_bindir}/viola-browser
%{_libexecdir}/luma-app-launchers/viola-browser
%{_datadir}/%{name}
%{_datadir}/dbus-1/services/org.projectluma.ViolaHost1.service
%{_user_tmpfilesdir}/luma-viola.conf
%dir %{_userunitdir}/dbus.socket.d
%{_userunitdir}/dbus.socket.d/50-luma-viola-runtime.conf
%{_datadir}/applications/viola-browser.desktop
%{_datadir}/applications/com.rhyme.viola.desktop
%{_datadir}/applications/luma-web-links.desktop
%{_datadir}/icons/hicolor/*/apps/*viola*

%changelog
* Sun Dec 27 2026 Project Luma <maintainers@projectluma.org> - 0.2.10-1.luma.59
- The image's part of Viola without the engine that nothing started any more
