#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# usage: tokay-luma-root.sh IN OUT FIRST_START [PHONES]
# IN is the initramfs folder of a Pixel 9 test image, FIRST_START the static
# aarch64 luma-phone-first-start.
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
in=$1 out=$2 first=$3 phones=${4:-$here/../../../src/luma-phone-helper/phones}
[ ! -e "$out" ] || { echo "refusing to replace $out" >&2; exit 1; }
file -b "$first" | grep -q 'ARM aarch64.*statically linked' || { echo "$first is not a static aarch64 program" >&2; exit 1; }
umask 022
cp -a "$in" "$out"
cd "$out"

# Google's firmware: the helper puts it into /var/lib/luma-fold/firmware.
rm -rf luma-fold/firmware usr/lib/firmware/brcm usr/lib/firmware/google usr/lib/firmware/cs40l26* usr/lib/firmware/._*
# The recorded GNSS start sequence and everything that needs it (GPS is off).
rm -rf luma-fold/gnss hooks-cleanup/87-luma-fold-gnss.sh
# Test access, test tools and the hooks that only serve them.
rm -rf luma-fold/usbnet hooks-cleanup/79-luma-fold-usbnet.sh luma-fold/survey hooks-cleanup/91-luma-fold-debug.sh \
	hooks-cleanup/92-luma-fold-autoreboot.sh hooks-cleanup/96-luma-fold-diag.sh hooks-cleanup/97-luma-fold-touchlog.sh
find . -name '._*' -delete

# The loader looks there from the start; nothing is copied any more.
cat > hooks-cleanup/85-luma-fold-firmware.sh <<'H'
#!/bin/sh
# The phone's firmware was copied from its own Android when Luma was installed.
[ -d /sysroot/var/lib/luma-fold/firmware ] || echo "luma-phone: no firmware on this phone" > /dev/kmsg
echo /var/lib/luma-fold/firmware > /sys/module/firmware_class/parameters/path
H
# The files of the vibration driver are there already.
sed -i '/^for f in \/usr\/lib\/firmware\/cs40l26/d' hooks-cleanup/86-luma-tokay-system.sh

# Android's slot is where the installer found it, not always the first one.
slot='slot=$(cat /var/lib/luma-phone/android-slot 2>/dev/null)'
for f in luma-fold/modem/luma-fold-modem.sh luma-fold/modem/luma-fold-modem-imsdb.sh; do
	grep -q '^slot=\$(sed ' "$f" || { echo "$f: no slot line" >&2; exit 1; }
	sed -i "s|^slot=\$(sed .*/proc/cmdline)|$slot|" "$f"
	grep -qF "$slot" "$f" || { echo "$f: slot line not changed" >&2; exit 1; }
done

mkdir -p luma-phone
install -m 0755 "$first" luma-phone/luma-phone-first-start
cp -r "$phones/tokay" luma-phone/config
install -m 0644 "$here/luma-phone-first-start.service" luma-phone/
install -m 0755 "$here/90-luma-phone-first-start.sh" hooks-cleanup/

# Nothing of Google's may be left, under any name.
python3 -I - "$phones" . <<'P'
import glob, hashlib, json, os, sys
known = {}
for path in glob.glob(f"{sys.argv[1]}/*/android/*.json"):
    v = json.load(open(path))
    for f in v["files"] + [f for w in v["wifi"] for f in w["files"]]:
        known[f["sha256"]] = f["from"]
extra = os.environ.get("GOOGLE_INDEX")
if extra:
    known.update((l[:64], l[66:].strip()) for l in open(extra) if not l.startswith("e3b0c44298fc"))
bad = [(p, known[h]) for r, _, fs in os.walk(sys.argv[2]) for p in (os.path.join(r, f) for f in fs)
       if os.path.isfile(p) and not os.path.islink(p) and (h := hashlib.sha256(open(p, "rb").read()).hexdigest()) in known]
for p, name in bad:
    print(f"{p} is Google's {name}", file=sys.stderr)
print(f"checked against {len(known)} of Google's files")
raise SystemExit(bool(bad))
P
