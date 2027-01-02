# SPDX-License-Identifier: MPL-2.0
#
# Built by scripts/packages/build-luma-python-app.sh luma-terminal. The
# tarball mirrors the repository: the app is src/luma-terminal.
#
# Installed beside the stock terminal for testing: its own application ID
# (org.projectluma.Terminal) and desktop file, and no Obsoletes or Conflicts.
Name:           luma-terminal
Version:        0.1.0
Release:        1.luma.13%{?dist}
Summary:        Terminal for Luma
License:        MPL-2.0
URL:            https://projectluma.org/
Source0:        %{name}.tar.gz

BuildArch:      noarch
BuildRequires:  gettext
BuildRequires:  python3-devel
BuildRequires:  python3-gobject
BuildRequires:  gtk4
BuildRequires:  libadwaita
BuildRequires:  luma-developer-platform >= 0.1.0-1.luma.78~preview.20260923.1
BuildRequires:  desktop-file-utils
BuildRequires:  dbus-daemon
BuildRequires:  xorg-x11-server-Xvfb
# Vte-3.91.typelib, the GTK 4 VTE the terminal widget comes from.
BuildRequires:  vte291-gtk4
Requires:       python3
# Programs for Windows are handed to luma-install.
Recommends:     luma-application-installer
Requires:       python3-gobject
Requires:       gtk4
Requires:       libadwaita
Requires:       luma-developer-platform >= 0.1.0-1.luma.126
Requires:       vte291-gtk4

%description
A terminal built on VTE and LumaUI: sessions, split panes that keep their
working folder, and command blocks you can select and act on.

%prep
%autosetup -n %{name}
cp src/%{name}/LICENSES/MPL-2.0.txt .

%build
# Pure Python over LumaUI; nothing to compile.

%install
app=src/luma-terminal
install -d %{buildroot}%{_datadir}/%{name}
cp -R $app/luma_terminal $app/style %{buildroot}%{_datadir}/%{name}/
install -d %{buildroot}%{_bindir}
cat >%{buildroot}%{_bindir}/%{name} <<'EOF'
#!%{python3} -sP
import sys
sys.path.insert(0, "%{_datadir}/%{name}")
from luma_terminal.terminal import main
raise SystemExit(main())
EOF
chmod 0755 %{buildroot}%{_bindir}/%{name}
install -d %{buildroot}%{_libexecdir}/luma-app-launchers
mv %{buildroot}%{_bindir}/%{name} %{buildroot}%{_libexecdir}/luma-app-launchers/%{name}
ln -s %{_libexecdir}/luma-app-launch %{buildroot}%{_bindir}/%{name}
install -D -m 0644 $app/data/icons/hicolor/scalable/apps/org.projectluma.Terminal.svg \
  %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/org.projectluma.Terminal.svg
# The wide tile the TV home shows (X-Luma-TV-Tile).
install -D -m 0644 $app/data/icons/hicolor/scalable/apps/org.projectluma.Terminal-tv.svg \
  %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/org.projectluma.Terminal-tv.svg
# The checkout's entry runs `python3 -m luma_terminal` from the tree; the
# installed one runs the launcher, which finds the package where it lives.
sed 's|^Exec=.*|Exec=%{name} %U|' $app/data/applications/org.projectluma.Terminal.desktop \
  >org.projectluma.Terminal.desktop
grep -Fxq 'Exec=%{name} %U' org.projectluma.Terminal.desktop
desktop-file-install --dir=%{buildroot}%{_datadir}/applications org.projectluma.Terminal.desktop
install -D -m 0644 $app/data/dbus-1/services/org.projectluma.Terminal.service \
  %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Terminal.service
for catalog in $app/po/*.po; do
  language=$(basename "$catalog" .po)
  install -d -m 0755 %{buildroot}%{_datadir}/locale/$language/LC_MESSAGES
  msgfmt --check -o %{buildroot}%{_datadir}/locale/$language/LC_MESSAGES/%{name}.mo "$catalog"
done
%find_lang %{name}
%py_byte_compile %{python3} %{buildroot}%{_datadir}/%{name}/luma_terminal

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/org.projectluma.Terminal.desktop
grep -Fxq 'Name=Terminal' %{buildroot}%{_datadir}/applications/org.projectluma.Terminal.desktop
grep -Fxq 'X-Luma-TV-Tile=org.projectluma.Terminal-tv' %{buildroot}%{_datadir}/applications/org.projectluma.Terminal.desktop
test -f %{buildroot}%{_datadir}/%{name}/style/terminal.css
%{python3} counted-unittest.py --self-test
dbus-run-session -- xvfb-run -a --server-args="-screen 0 1280x800x24" env GSK_RENDERER=cairo GDK_DEBUG=no-portals PYTHONPATH=$PWD/src/luma-terminal %{python3} counted-unittest.py src/luma-terminal/tests 8
# The installed launcher imports from the installed tree, VTE included.
PYTHONPATH= %{python3} -c "import sys; sys.path.insert(0, '%{buildroot}%{_datadir}/%{name}'); import gi; gi.require_version('Vte', '3.91'); from gi.repository import Vte; import luma_terminal.terminal"
# A real shell spawned in the terminal, a command delivered, selected, split
# and a new session opened, under a private X server and session bus.
cd src/luma-terminal
SHELL=/bin/bash dbus-run-session -- xvfb-run -a --server-args="-screen 0 1280x800x24" \
  env GSK_RENDERER=cairo PYTHONPATH=$PWD %{python3} tests/smoke_vte.py
SHELL=/bin/bash dbus-run-session -- xvfb-run -a --server-args="-screen 0 1280x800x24" \
  env GSK_RENDERER=cairo PYTHONPATH=$PWD %{python3} tests/smoke_lifecycle.py
# A cold standard Application.Open call reaches this source with exact directory
# URIs; the test verifies real child-shell working folders and rejects documents.
open_data=$(mktemp -d "$PWD/terminal-open.XXXXXX")
mkdir -p "$open_data/dbus-1/services"
printf '[D-BUS Service]\nName=org.projectluma.Terminal\nExec=%{python3} %s/tests/smoke_open.py --service\n' "$PWD" \
  > "$open_data/dbus-1/services/org.projectluma.Terminal.service"
SHELL=/bin/bash XDG_DATA_HOME="$open_data" PYTHONPATH=$PWD GSK_RENDERER=cairo xvfb-run -a --server-args="-screen 0 1280x800x24" dbus-run-session -- \
  %{python3} tests/smoke_open.py

%files -f %{name}.lang
%{_libexecdir}/luma-app-launchers/%{name}
%license MPL-2.0.txt
%{_bindir}/%{name}
%{_datadir}/%{name}/
%{_datadir}/applications/org.projectluma.Terminal.desktop
%{_datadir}/dbus-1/services/org.projectluma.Terminal.service
%{_datadir}/icons/hicolor/scalable/apps/org.projectluma.Terminal.svg
%{_datadir}/icons/hicolor/scalable/apps/org.projectluma.Terminal-tv.svg

%changelog
* Wed Nov 25 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.12
- A program typed into a new session waits until the shell has drawn its
  prompt; a shell that never settles gets the path typed plain, without paste
  markers, and still no Return for a downloaded program.
- Callers are held by their pidfd; a ProcessFD the bus names but doesn't
  deliver makes the caller a sandbox; only a bus that offers none falls back
  to the pid and its start time.
- Open over D-Bus opens folders only, whoever sends it. Programs run through
  org.projectluma.Terminal1.RunProgram, which answers the host and the signed
  Files app only; any other app is refused. A program from the internet is
  typed at the prompt and runs when the person presses Return.
- Open never runs a program, also when it starts Terminal. luma-terminal
  PROGRAM hands the program to RunProgram from the launching process. A
  program name with a control character is refused, and a program is typed
  inside a bracketed paste.
- A session an app opened at a folder (Open, or OpenFolder from a sandbox)
  starts with a line saying which app opened it and where, and runs with
  git's core.fsmonitor and hooks turned off for that session. The person's
  own launches (luma-terminal FOLDER goes to OpenFolder) are unchanged.
- Terminal1.Open (the shape of org.freedesktop.Application.Open) is Files'
  Open in Terminal: the host and the signed Files get a plain session.

* Wed Nov 18 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.11
- Package files are world-readable when the checkout has restrictive default ACLs.

* Wed Nov 18 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.10
- Opening an executable file runs it in a new session in its folder.

* Sat Oct 31 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.9
- Require the developer platform that ships the shared application launcher.

* Fri Oct 30 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.8.mobile20261030.1
- Use the shared prepared application launcher

* Mon Oct 19 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.6.creator20261019.1
- Close exited terminal panes and terminate shells and foreground jobs on close.

* Sat Sep 26 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.4.creator20261004.1
- Release build from the reconciled 2026-09-28 tree.

* Sat Sep 26 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- LumaUI port update: the app follows the latest approved design.

* Sat Sep 26 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First package, installed beside the stock terminal for testing.
