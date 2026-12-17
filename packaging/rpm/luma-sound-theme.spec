Name:           luma-sound-theme
Version:        0.1.0
Release:        2.luma.1%{?dist}
Summary:        Project Luma event sound theme
License:        MPL-2.0 AND Apache-2.0 AND CC-BY-SA-4.0
BuildArch:      noarch
Source0:        %{name}.tar.gz
Source1:        LICENSE
Source2:        Apache-2.0.txt
Source3:        CC-BY-SA-4.0.txt
Requires:       sound-theme-freedesktop
Requires(post): /usr/bin/glib-compile-schemas
Requires(post): /usr/bin/touch
Requires(postun): /usr/bin/glib-compile-schemas
Requires(postun): /usr/bin/touch
BuildRequires:  glib2
BuildRequires:  gsettings-desktop-schemas
BuildRequires:  python3

%description
Luma's freedesktop.org sound theme. It inherits every event sound from the
freedesktop theme and disables audio-volume-change, so changing the volume
makes no sound, and bell, so the error bell (Backspace with nothing to
delete, and refused actions like it) is silent; Luma shows the volume change
on screen instead, and the error bell has no replacement. It becomes the
default sound theme through a GSettings schema override. Event sounds stay
enabled, and every other event keeps its freedesktop sound. Removing the
package restores the freedesktop theme. Original button press and release
clicks are provided in the Luma theme itself.

%prep
%setup -q -n %{name}
cp %{SOURCE1} LICENSE
mkdir -p LICENSES
cp %{SOURCE2} LICENSES/Apache-2.0.txt
cp %{SOURCE3} LICENSES/CC-BY-SA-4.0.txt

%build
python3 generate_button_sounds.py stereo

%install
install -D -m 0644 index.theme %{buildroot}%{_datadir}/sounds/luma/index.theme
install -D -m 0644 stereo/audio-volume-change.disabled \
  %{buildroot}%{_datadir}/sounds/luma/stereo/audio-volume-change.disabled
install -D -m 0644 stereo/bell.disabled \
  %{buildroot}%{_datadir}/sounds/luma/stereo/bell.disabled
install -D -m 0644 stereo/button-pressed.wav \
  %{buildroot}%{_datadir}/sounds/luma/stereo/button-pressed.wav
install -D -m 0644 stereo/button-released.wav \
  %{buildroot}%{_datadir}/sounds/luma/stereo/button-released.wav
install -D -m 0644 10_luma-sound-theme.gschema.override \
  %{buildroot}%{_datadir}/glib-2.0/schemas/10_luma-sound-theme.gschema.override

%check
# The override applies to the shipped schema and selects this theme.
schemas=$(mktemp -d)
cp %{_datadir}/glib-2.0/schemas/org.gnome.desktop.sound.gschema.xml "$schemas/"
cp %{buildroot}%{_datadir}/glib-2.0/schemas/10_luma-sound-theme.gschema.override "$schemas/"
glib-compile-schemas --strict "$schemas"
test "$(GSETTINGS_SCHEMA_DIR=$schemas GSETTINGS_BACKEND=memory gsettings get org.gnome.desktop.sound theme-name)" = "'luma'"
test "$(GSETTINGS_SCHEMA_DIR=$schemas GSETTINGS_BACKEND=memory gsettings get org.gnome.desktop.sound event-sounds)" = "true"
rm -rf "$schemas"
grep -qx 'Inherits=freedesktop' %{buildroot}%{_datadir}/sounds/luma/index.theme
test -e %{buildroot}%{_datadir}/sounds/luma/stereo/audio-volume-change.disabled
test -e %{buildroot}%{_datadir}/sounds/luma/stereo/bell.disabled
# Only the two intended events are silenced; nothing else in this theme's own
# stereo directory is disabled, so every other event still falls through to
# the inherited freedesktop sound.
disabled_count=$(find %{buildroot}%{_datadir}/sounds/luma/stereo -name '*.disabled' | wc -l)
test "$disabled_count" -eq 2
python3 generate_button_sounds.py --check %{buildroot}%{_datadir}/sounds/luma/stereo
cmp stereo/button-pressed.wav %{buildroot}%{_datadir}/sounds/luma/stereo/button-pressed.wav
cmp stereo/button-released.wav %{buildroot}%{_datadir}/sounds/luma/stereo/button-released.wav
test ! -e %{buildroot}%{_datadir}/sounds/freedesktop
grep -q '^SPDX-License-Identifier: CC-BY-SA-4.0$' stereo/button-pressed.wav.license
grep -q '^SPDX-License-Identifier: CC-BY-SA-4.0$' stereo/button-released.wav.license

%post
if [ -d %{_datadir}/sounds/luma ]; then
  /usr/bin/touch %{_datadir}/sounds/luma || :
fi
/usr/bin/glib-compile-schemas %{_datadir}/glib-2.0/schemas &>/dev/null || :

%postun
if [ -d %{_datadir}/sounds/luma ]; then
  /usr/bin/touch %{_datadir}/sounds/luma || :
fi
/usr/bin/glib-compile-schemas %{_datadir}/glib-2.0/schemas &>/dev/null || :

%files
%license LICENSE
%license LICENSES/Apache-2.0.txt
%license LICENSES/CC-BY-SA-4.0.txt
%license stereo/button-pressed.wav.license
%license stereo/button-released.wav.license
%doc README.md
%{_datadir}/sounds/luma/
%{_datadir}/glib-2.0/schemas/10_luma-sound-theme.gschema.override

%changelog
* Thu Dec 17 2026 Davide Ariel Rossolato <arielrossolato@gmail.com> - 0.1.0-@RELEASE@
- Add original button press and release sounds to the Luma theme.
- Refresh the theme and GLib schema caches on install and removal.
* Thu Sep 17 2026 Project Luma <builds@project-luma.local> - 0.1.0-2.luma.1
- Luma sound theme: also disable bell, the system error-bell sound, as a
  backstop behind the gtk-error-bell and audible-bell defaults.
* Wed Sep 16 2026 Project Luma <builds@project-luma.local> - 0.1.0-1.luma.1
- Luma sound theme: freedesktop sounds without audio-volume-change.
