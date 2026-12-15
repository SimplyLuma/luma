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
| First-time setup (`src/luma-setup`) | `luma-setup` | pt_BR (draft, unreviewed) |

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

## Adding a language

1. Regenerate the template from the component's directory, for example
   `meson setup build && meson compile -C build luma-setup-pot`, or
   `xgettext --from-code=UTF-8 --keyword=_ --keyword=N_ --keyword=ngettext:1,2 -f po/POTFILES.in -o po/luma-setup.pot`.
2. `msginit -i po/luma-setup.pot -l <lang> -o po/<lang>.po` and translate it.
3. Add the language code to `po/LINGUAS`.
4. Check it: `msgfmt --check --statistics -o /dev/null po/<lang>.po`.

To update an existing catalog after the template changed:
`msgmerge -U po/<lang>.po po/<domain>.pot`.

Catalogs are compiled and installed by the component's meson build
(`i18n.gettext()`), and packaged through `%find_lang`.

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
