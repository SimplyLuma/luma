#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# usage: tokay-luma-root.sh IN OUT FIRST_START [PHONES]
# IN is the initramfs folder of a Pixel 9 test image, FIRST_START the static
# aarch64 luma-phone-first-start.
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
in=$1 out=$2 first=$(realpath "$3") phones=${4:-$here/../../../src/luma-phone-helper/phones}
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
	hooks-cleanup/92-luma-fold-autoreboot.sh hooks-cleanup/96-luma-fold-diag.sh hooks-cleanup/97-luma-fold-touchlog.sh \
	hooks/10-verbose-initfs.sh hooks-cleanup/81-luma-fold-testclean.sh hooks-cleanup/98-luma-fold-gpu.sh \
	luma-fold/modem/luma-fold-modem-test.sh luma-fold/modem/luma-fold-modem-dm.py
# Phosh and its preload shims: the images this installs sign in with GDM and GNOME Shell.
rm -rf hooks-cleanup/90-luma-fold-pixman.sh hooks-cleanup/94-luma-fold-phosh-*.sh luma-fold/phosh-shell \
	luma-fold/luma-fold-ph*.so luma-fold/fold-touch-gate.py
# The boot image starts a root shell over USB when a volume key is held or a
# start fails, and offers a network there. Not on anybody's phone. And it leaves
# Luma as small as its image. Appended, so that these definitions count.
replace() { # FILE ADDITION FUNCTION...
	local file=$1 f; cat "$here/$2" >> "$file"; shift 2
	sh -n "$file"
	for f; do [ "$(grep -c "^$f()" "$file")" = 2 ] || { echo "$file: $f isn't replaced" >&2; exit 1; }; done
}
replace init_functions.sh init-installed.sh debug_shell check_keys export_logs setup_usb_network start_unudhcpd fail_halt_boot check_filesystem
replace init_functions_2nd.sh resize-installed.sh resize_root_filesystem
rm -f usr/bin/unudhcpd
# Belongs to the Fairphone this initramfs comes from: sda12 is not super here.
sed -i 's/^deviceinfo_super_partitions=.*/deviceinfo_super_partitions=""/' usr/share/deviceinfo/deviceinfo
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

# SELinux is enforcing. What runs from /run is started by a shell: that takes it
# out of init_t. Everything else gets its label from 99-luma-labels.sh.
sed -i 's|^ExecStart=/run/luma-fold/boot-success.sh|ExecStart=/bin/sh /run/luma-fold/boot-success.sh|' hooks-cleanup/78-luma-fold-boot-success.sh
grep -q '^ExecStart=/bin/sh /run/luma-fold/boot-success.sh' hooks-cleanup/78-luma-fold-boot-success.sh || { echo "hook 78: no start line" >&2; exit 1; }

# The modem's programs always run from this image's copy. The system's own
# ModemManager has a domain of its own, which may not talk to the others.
f=hooks-cleanup/82-luma-fold-modem.sh
sed -i 's|^	if cmp -s /luma-fold/modem-stack/usr/bin/sit-proxy /sysroot/usr/bin/sit-proxy &&$|	if false \&\& cmp -s /luma-fold/modem-stack/usr/bin/sit-proxy /sysroot/usr/bin/sit-proxy \&\&|' $f
grep -q '^	if false && cmp -s' $f && sh -n $f || { echo "$f: the choice of the modem's programs isn't where it was" >&2; exit 1; }

mkdir -p luma-phone
install -m 0755 "$first" luma-phone/luma-phone-first-start
cp -r "$phones/tokay" luma-phone/config
install -m 0644 "$here/luma-phone-first-start.service" luma-phone/
install -m 0755 "$here/90-luma-phone-first-start.sh" "$here/99-luma-labels.sh" hooks-cleanup/
install -m 0644 "$here/luma-labels" luma-phone/labels
# A program in /var that no label rule names would run as init_t, or not at all.
grep -rhoE '(ExecStart|ExecStop|ExecStopPost|ExecStartPre)=-?/(var|run|etc)/[^ ]*' luma-fold hooks-cleanup luma-phone | sort -u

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
