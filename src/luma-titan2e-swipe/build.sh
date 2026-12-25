#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
# Build into an empty staging directory. No device access or system changes.
set -eu
umask 022
test "$#" = 2 || { echo "usage: $0 STEVIA_ARCHIVE NEW_OUTPUT_DIRECTORY" >&2; exit 2; }
src=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
archive=$(realpath "$1")
out=$(realpath -m "$2")
echo "e6c421068f930fb63c5fd8ba429b5df824e7a67a9fa0842f5499ae637b4d2179  $archive" | sha256sum -c -
mkdir "$out"
cd "$out"
tar -xzf "$archive"
cd stevia-v0.55.0
patch --fuzz=0 -p1 < "$src/stevia-no-startup-backspace.patch"
meson setup ../stevia-build . --prefix=/usr --buildtype=release --wrap-mode=nodownload \
    -Dtests=true -Dgtk_doc=false -Dman=false
meson compile -C ../stevia-build -j 3
cd "$out"
mkdir work
cd work
cp "$src"/*.py "$src"/titan-swipe "$src"/titan-pad-reader .
"${WORDLIST_PYTHON:-python3}" -IB makedict.py
proto=../stevia-v0.55.0/protocol/input-method-unstable-v2.xml
wayland-scanner client-header "$proto" ime.h
wayland-scanner private-code "$proto" protocol.c
cc -Wall -Wextra -Werror -fPIC -shared -O3 "$src/decode.c" -o libdecode.so -lm
cc -Wall -Wextra -Wno-unused-parameter -Werror -fPIC -shared -O2 -I. \
    "$src/bridge.c" protocol.c -o libglide-ime.so -lwayland-client
strip -o stevia-return ../stevia-build/src/phosh-osk-stevia
mkdir -p locale/tr/LC_MESSAGES
msgfmt -c "$src/tr.po" -o locale/tr/LC_MESSAGES/titan-swipe.mo
desktop-file-validate "$src"/*.desktop

root=$out/stage
lib=$root/usr/local/libexec/luma-titan2e-swipe
install -d "$lib" "$lib/locale/tr/LC_MESSAGES" "$root/usr/local/share/applications" \
    "$root/etc/systemd/system" "$root/etc/systemd/user"
install -m 0755 titan-swipe titan-pad-reader stevia-return "$src/install-osk" "$lib/"
install -m 0644 glide.py panel.py t3_context.py session.py libdecode.so libglide-ime.so \
    en.tsv tr.tsv WORDLISTS.md "$lib/"
install -m 0644 locale/tr/LC_MESSAGES/titan-swipe.mo "$lib/locale/tr/LC_MESSAGES/"
install -m 0644 "$src"/*.desktop "$root/usr/local/share/applications/"
install -m 0644 "$src"/titan-pad.socket "$src"/titan-pad@.service "$root/etc/systemd/system/"
install -m 0644 "$src/titan-glide.service" "$root/etc/systemd/user/"
echo "Staged in $root"
