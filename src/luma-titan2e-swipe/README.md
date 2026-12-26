<!-- SPDX-License-Identifier: CC-BY-4.0 -->
<!-- Copyright 2026 Murat Angin -->
# Swipe typing on the Titan 2 Elite

This optional experiment uses the touch sensor under the physical QWERTY
keyboard on the standard Titan 2 Elite. It provides a touch viewer, a practice
editor and a temporary Wayland input method. English and Turkish recognition
run offline. Installing the tools leaves the normal keyboard in place.
No changes to the image, kernel, firmware, key bindings or boot partitions
are required.

## Try it

1. Open **Swipe Typing** and choose **Calibrate**. Touch the center of each
   highlighted key in order, then lift. Do not press the switches. The nine
   samples fit a mapping that also handles reversed sensor axes and skew.
2. Slide one finger over H, E, L, O and lift. Look for **Hello**. Slide over
   W, O, R, L, D to accept the first word and continue. Confident matches
   commit after 1.55 seconds. Tap another candidate before then to correct
   the word. Less certain matches wait for a tap.
3. Switch **EN** to **TR** for Turkish. Trace D, U, N, Y, A for *dünya*.
   Accented letters share their base key, so some words have the same path.
   **Options** lets you add or remove personal words per language.
4. To try other applications, choose **Options → Use in apps**. The strip
   only reads the sensor for supported text fields. Tap ↶ to dismiss a
   suggestion or × to restore the previous keyboard. Locking the session
   or five minutes of inactivity ends this mode. Check a blank draft first.
5. **Keyboard Touch Test** shows the contacts, key estimates, path, direction
   and timing. It shares the calibration. Close system input before running
   either foreground tool. Switching away pauses the reader. Use **Start**
   to resume. A test run lasts at most five minutes.

## Hardware and privacy

This is a bring-up tool for the standard MT6878 board. The reader was exercised
on `7.2.0-luma-titan2e-m2-g5288ca7d6566`. The units allow any 7.2 kernel built
for this phone; other builds still need physical verification. Do not enable
this on another board, a Pro variant or a kernel with its own keyboard touch
driver.

Pressing a key types it as always. The reader also listens to the built-in
keyboard, only to tell the tools that a key went down, never which one: a
finger that pushes a key down is not taken for a stroke.

The socket activates one short-lived reader. It checks the device tree model
and I²C controller, rejects an existing client at bus 2 address 0x5b, requests
GPIO 75 for interrupts and 4/59 for reset and enable, then checks the
1080 × 600 sensor identity. It uses the legacy GPIO character-device ABI
and fixed controller transactions. Clients cannot issue bus commands.
The reader has no network access and never programs firmware. When it exits
it releases the lines. Check the wiring and driver ownership again before
supporting a different kernel.

The socket is restricted to the local `luma` user. Any process running as that
user can request contact data while it is listening. Leave it stopped when
unused. The tools do not log strokes or editor text. Calibration, language and
explicit personal vocabulary live in `$XDG_CONFIG_HOME/titan-glide` (normally
`~/.config/titan-glide`). The reader never receives the editor contents.

The Wayland bridge accepts ordinary, free-form and name fields. It rejects
password, PIN, terminal, hidden and sensitive input reported by the client.
Focus changes invalidate pending words. Applications must report their field
types correctly. If a T3 Code composer omits surrounding text, an optional
AT-SPI fallback checks the focused editable composer and reads up to two
characters before its caret to decide spacing and capitalization. It skips
selections and ambiguous contexts. This requires an accessible composer
with a name starting with “Message ”. No T3 Code account or agent is needed.

## Build and test

Use a clean Fedora 44 **aarch64** build host. Run commands from this directory.
The full build includes a private return copy of Stevia and requires its
source archive. The build does not fetch dependencies or install anything.

```sh
sudo dnf install gcc gettext desktop-file-utils python3 python3-pip python3-gobject \
    python3-cairo gtk3 gtk4 gtk4-layer-shell at-spi2-core wayland-devel \
    wayland-protocols-devel xorg-x11-server-Xvfb xorg-x11-xauth dbus-daemon \
    meson ninja-build patch dconf-devel gmobile-devel gnome-desktop3-devel \
    gsettings-desktop-schemas-devel gtk3-devel libhandy-devel json-glib-devel \
    feedbackd-devel systemd-devel libxkbcommon-devel hunspell-devel \
    gobject-introspection-devel curl rpm cpio
work=$(mktemp -d)
python3 -m venv "$work/words"
"$work/words/bin/pip" install wordfreq==3.1.1
curl --fail --location -o "$work/stevia.src.rpm" \
    https://kojipkgs.fedoraproject.org/packages/stevia/0.55.0/1.fc44/src/stevia-0.55.0-1.fc44.src.rpm
(cd "$work" && rpm2cpio stevia.src.rpm | cpio -id '*stevia-v0.55.0.tar.gz')
WORDLIST_PYTHON="$work/words/bin/python" ./build.sh "$work/stevia-v0.55.0.tar.gz" "$work/out"
./check.sh "$work/out"
```

The build verifies the source archive's SHA-256, builds two small native
libraries and generates the dictionaries and credits. The check script runs
the parser, decoder, focus, privacy, provider and GTK tests with synthetic
events, plus the Stevia suite. No phone or privileged test process is needed.
The optional `python3 -B "$work/out/work/bench.py"` benchmark uses synthetic
paths. Its scores do not measure human accuracy.

## Local install on a test phone

Use the staging tree only on the supported phone. The runtime needs Python 3,
PyGObject, Cairo, GTK 3 and 4, GTK4 Layer Shell, libwayland-client, the Fedora
Stevia 0.55.0 package and a Phosh session. Check `uname -r`, the board and
`id -un` first. Use a clean installation without an earlier prototype or
conflicting sensor service. Inspect the staging tree before installing it.
If built elsewhere, copy just the staging directory to the phone and set
`stage` to that location.

```sh
stage="$work/out/stage"
sudo install -d /usr/local/libexec /usr/local/share/applications /etc/systemd/user
sudo cp -R "$stage/usr/local/libexec/luma-titan2e-swipe" /usr/local/libexec/
sudo install -m 0644 "$stage"/usr/local/share/applications/*.desktop /usr/local/share/applications/
sudo install -m 0644 "$stage"/etc/systemd/system/titan-pad* /etc/systemd/system/
sudo install -m 0644 "$stage/etc/systemd/user/titan-glide.service" /etc/systemd/user/
sudo systemctl daemon-reload
systemctl --user daemon-reload
sudo systemctl start titan-pad.socket
```

Only the current boot is enabled by these instructions. The socket does not
start the hardware until a client connects. The user service starts on demand.
The practice editor works independently of the system input method.

Stevia 0.55.0 sends a delayed Backspace at startup to obtain a serial. When
returning from another input method this can remove the last character of a
live draft. The return helper checks the installed provider and its digest,
uses the matching locally built copy without this synthetic key for that
start, then removes its runtime override. A previously inactive provider
stays inactive. A changed or unsupported active provider blocks takeover.
The distribution executable stays intact.

For a manual regression test, type two words in a new draft, switch fields
with a suggestion pending, check that nothing is inserted into a password
field, and close the strip. Wait two seconds and verify the last letter.
`ime-test.py` is a separate hardware-only test for a disposable Wayland
session with the normal provider stopped. It injects test words through the
input method. It is excluded from the installed files and automated checks.

## Stop and remove

Close both tools and exit system input. Stop the socket before removing its
units. These commands leave your local vocabulary and calibration intact.

```sh
systemctl --user stop titan-glide.service
sudo systemctl stop titan-pad.socket
sudo rm -f /etc/systemd/user/titan-glide.service /etc/systemd/system/titan-pad.socket \
    /etc/systemd/system/titan-pad@.service /usr/local/share/applications/io.titan.Glide.desktop \
    /usr/local/share/applications/io.titan.Swipe.desktop
sudo systemctl daemon-reload
systemctl --user daemon-reload
sudo rm -r /usr/local/libexec/luma-titan2e-swipe
```

## Sources

Original code is Apache-2.0. The generated word lists use
[wordfreq 3.1.1](https://github.com/rspeer/wordfreq) by Robyn Speer and
contributors. The generator retains the data credits and CC BY-SA 4.0
terms in `WORDLISTS.md`. [Stevia](https://gitlab.gnome.org/World/Phosh/stevia)
and the return patch are GPL-3.0-or-later. The Wayland protocol definition
is read from that archive and retains its upstream notice. Keep the matching
source, license texts and attributions with any redistribution. No generated
dictionary, vendor firmware, user profile or compiled binary is checked in.
