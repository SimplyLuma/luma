# Translating Luma

Luma's own components use GNU gettext, one domain per component. Components
from Fedora and GNOME keep their upstream catalogs; Luma patches to them add
English strings that upstream catalogs don't have yet.

## Components that are translatable

`tools/i18n/components.json` lists every Luma component that has been
converted: its gettext domain, the sources scanned, its `POTFILES.in` and the
baseline of strings it leaves unmarked on purpose. Each listed component has a
`po/` directory with:

- `POTFILES.in`: the source files with translatable strings
- `LINGUAS`: the languages with a catalog
- `<domain>.pot`: the template translators start from
- `<lang>.po`: one catalog per language
- `unmarked.txt`: strings deliberately left in English (product names, the
  name a language gives itself, greetings shown in their own language)

| Component | Domain | Languages |
|---|---|---|
| First-time setup (`src/luma-setup`) | `luma-setup` | pl, pt_BR (draft, unreviewed) |
| Installer (`src/luma-installer-atlas`) | `luma-installer-atlas` | pl, pt_BR (draft, unreviewed) |
| Background activity (`src/luma-background`) | `luma-background` | pl |
| Nearby sharing service (`src/luma-nearby-hand`) | `luma-nearby-hand` | pl, pt_BR (both draft, unreviewed) |
| Calculator (`src/luma-calculator`) | `luma-calculator` | pl |
| Home widgets (`src/luma-home-widgets`) | `luma-home-widgets` | pl |
| GNOME Shell additions (`patches/gnome-shell`) | `gnome-shell` | pl, pt_BR (draft, unreviewed) |
| Filer additions (`patches/nautilus`) | `nautilus` | pl |
| Settings additions (`patches/gnome-control-center`) | `gnome-control-center-2.0` | pl (sidebar, Wi‑Fi, Network, Bluetooth, Nearby, Appearance, Home Screen, Dash, Notifications, Search, Displays, Beam, Sound, Power, Mouse & Touchpad, Keyboard, Printers, Apps, Default apps, Removable media, app permissions, Privacy & Security, Users, Sharing, Remote Desktop, Secure Shell, Region & Language, Date & Time, About, Online Accounts, Wellbeing, Sync, Accessibility, Windows & Workspaces) |

A catalog marked *draft, unreviewed* in its header was written without review
by a native speaker. Review by a speaker of the language is welcome.

## Marking strings

Python:

```python
from .i18n import _, ngettext, N_

label(_("Time zone"))
_("Password for {network}").format(network=ssid)      # placeholders, not f-strings
ngettext("{count} app", "{count} apps", count).format(count=count)
HEADING = N_("Set up this Luma")                      # module constants: N_() here, _(HEADING) where shown
```

Never build a sentence from translated fragments or put translatable text in
an f-string; give the translator the whole sentence with named placeholders.

`python3 tools/i18n/check_strings.py` runs in the Source checks. It fails when
a listed component gains a user-facing string that is not marked and not in
its `unmarked.txt`, when `unmarked.txt` names a string that is gone, or when a
file with translatable strings is missing from `POTFILES.in`. A line ending in
`# i18n: ignore` is skipped (use it for text a person never sees).

## Luma's additions to GNOME components

Strings that Luma's patches add to a GNOME component use the component's own
domain (`gnome-shell` for the shell, `nautilus` for Filer, `gnome-control-center-2.0` for Settings), but upstream
catalogs don't have them.
`patches/<component>/po/` holds a supplemental template, `luma-<component>.pot`,
and one catalog per language; the spec merges each catalog into the upstream
`po/<lang>.po` in `%prep` (`msgcat --use-first`, so upstream translations win;
upstream's obsolete `#~` entries are dropped first, or they would win too).
Filer is also built as a Flatpak; `packaging/nautilus/flatpak-source.py` merges
its catalogs the same way.

The checker reads the lines a patch adds to `.js` files, and what the whole
series leaves in `.c` files, so a new string must be marked like any other.
Settings pages that aren't marked yet are listed under `unconverted` in
`components.json`; whoever marks a page takes it off that list, and new files
start marked. C text a person never sees gets
`/* i18n: ignore */` at the end of its line. To refresh the template after patches changed,
unpack the source twice, once as released and once with Luma's patches and
`%prep` applied (`rpmbuild -bp`), then:

```sh
tools/i18n/supplemental_pot.py UPSTREAM_TREE PATCHED_TREE patches/gnome-shell/po/luma-gnome-shell.pot
msgmerge -U --no-fuzzy-matching patches/gnome-shell/po/pt_BR.po patches/gnome-shell/po/luma-gnome-shell.pot
```

## Adding a language

1. Regenerate the template from the component's directory, for example
   `meson setup build && meson compile -C build luma-setup-pot`, or
   `xgettext --from-code=UTF-8 --keyword=_ --keyword=N_ --keyword=ngettext:1,2 -f po/POTFILES.in -o po/luma-setup.pot`.
2. `msginit -i po/luma-setup.pot -l <lang> -o po/<lang>.po` and translate it.
3. Add the language code to `po/LINGUAS`.
4. Check it: `msgfmt --check --statistics -o /dev/null po/<lang>.po`.

To update an existing catalog after the template changed:
`msgmerge -U po/<lang>.po po/<domain>.pot`.

Atlas (JavaScript) marks text with `_()`, `N_()`, `ngettext()` and
`format(_("Install on {drive}"), { drive })` from `src/i18n.js`; its catalogs
are compiled into the bundle by `build.js`, so step 1 changes the installer's
language at once. Its template: from `src/luma-installer-atlas`,
`xgettext --from-code=UTF-8 -L JavaScript --keyword=_ --keyword=N_ --keyword=C_:1c,2 --keyword=ngettext:1,2 -f po/POTFILES.in -o po/luma-installer-atlas.pot`.

Other catalogs are compiled and installed by the component's meson build
(`i18n.gettext()`), or by the spec for `luma-background`,
`luma-calculator` and `luma-nearby-hand`, which have no build system, and packaged through `%find_lang`.

## Using Luma in another language

Settings, *System*, *Region & Language* sets the language of your account
(log out and back in) and, under *Login Screen*, the language of the login
screen. The same from a terminal:

```sh
localectl set-locale LANG=pt_BR.UTF-8          # login screen and system default
busctl call org.freedesktop.Accounts /org/freedesktop/Accounts/User$(id -u) \
  org.freedesktop.Accounts.User SetLanguage s pt_BR.UTF-8    # your account
```

Every glibc locale is installed in Luma images, so no language pack is needed.
