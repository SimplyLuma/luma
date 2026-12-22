#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Realme 6 Pro (reatoll) boot image: the pmOS donor boot image's ramdisk and
# header, the ported SM7125 kernel and the proven cam8-lineage DTB, and a
# command line that names no deployment.
#
# The donor (a pmOS reatoll boot image, kernel 7.3.3) supplies the ramdisk:
# a full postmarketOS initramfs whose modules belong to the donor kernel and
# are never loaded by the Luma kernel; every driver the boot needs before the
# root filesystem mounts is built into the SM7125 kernel. One more cpio
# archive is appended after the donor ramdisk: scripts/mobile/
# fp6-native-init-functions.sh as /init_functions.sh (which leaves /boot on
# the root filesystem, where ostree writes its boot entries, instead of
# mounting LumaBoot there) and the shared OSTree boot resolver
# (scripts/mobile/common/initramfs): /usr/lib/luma/ostree-boot.sh and
# /hooks-extra/50-luma-ostree-default.sh, which point /ostree/root.<slot> at
# ostree's default deployment on every boot, and /usr/lib/ostree/
# ostree-prepare-root, the shared wrapper that runs the deployment's own
# prepare-root binary through the deployment's loader (the donor ramdisk has
# no ostree tooling and the initramfs none of the binary's shared libraries).
# ostree=/ostree/root.a names the slot link and androidboot.slot_suffix=_a
# the slot: LumaBoot passes the image's command line through unchanged
# (verified on hardware), so the image carries both. One boot image
# serves every nightly, rpm-ostree upgrade and rollback; it changes only with
# the kernel or the initramfs.
#
# The overlay also carries the OSTree marker /etc/luma-fp6-ostree: the shared
# resolver and init_functions.sh are gated on it, and the pmOS donor ramdisk
# does not include it. Without the marker the resolver no-ops and the image
# would boot a fixed deployment, which the porting guide forbids.
#
# --debug builds the development variant: it loads the g_serial module in
# the initramfs and routes the console to ttyGS0, so a boot that never
# reaches the UI can still be followed and driven over USB. Release boot
# images carry no console; a --debug image is never the release image.
#
# usage: build-reatoll-boot-image.sh --donor FILE --kernel FILE --dtb FILE --output FILE
#        [--debug --g-serial FILE]
#
# Needs AOSP's mkbootimg.py, unpack_bootimg.py and avbtool.py (MKBOOTIMG,
# UNPACK_BOOTIMG, AVBTOOL, default: on PATH), cpio, gzip and python3.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
device="$repo_root/devices/realme/reatoll"
shared="$repo_root/scripts/mobile/common/initramfs"
fail() { printf 'build-reatoll-boot-image: %s\n' "$*" >&2; exit 1; }
# The generic phone userdata image's filesystems (scripts/mobile/build-phone-userdata.sh).
root_uuid=03797c05-cf87-4eda-adc4-6ce111baf2d3
boot_uuid=032D-57AD

# The donor pmOS boot image (kernel 7.3.3, cam8 lineage) and the pieces taken
# from it, pinned so a changed donor is an explicit decision.
donor_sha256=57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a
donor_ramdisk_sha256=46946c93447b0a8b01765d27d2e7232421c4a95d79f2b5892c350d095a83f763
init_functions=scripts/mobile/fp6-native-init-functions.sh
init_functions_sha256=46bdcf79081c76d9619ca2fdb6d94ff9e829090d4817de15e3ad24b50ced00c1

donor="" kernel="" dtb="" output="" debug="" g_serial=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --donor) donor=$(realpath -e "${2:?}"); shift 2 ;;
    --kernel) kernel=$(realpath -e "${2:?}"); shift 2 ;;
    --dtb) dtb=$(realpath -e "${2:?}"); shift 2 ;;
    --output) output=${2:?}; shift 2 ;;
    --debug) debug=1; shift ;;
    --g-serial) g_serial=$(realpath -e "${2:?}"); shift 2 ;;
    *) sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2 ;;
  esac
done
[ -n "$donor" ] && [ -n "$kernel" ] && [ -n "$dtb" ] && [ -n "$output" ] || fail "missing arguments"
if [ -n "$debug" ] || [ -n "$g_serial" ]; then
  { [ -n "$debug" ] && [ -n "$g_serial" ]; } || fail "--debug and --g-serial go together"
fi
for f in "$shared/luma-ostree-boot.sh" "$shared/hooks-extra/50-luma-ostree-default.sh" "$shared/ostree-prepare-root"; do
  [ -f "$f" ] || fail "missing $f (the shared OSTree boot resolver)"
done
mkbootimg=${MKBOOTIMG:-mkbootimg.py} unpack=${UNPACK_BOOTIMG:-unpack_bootimg.py} avbtool=${AVBTOOL:-avbtool.py}

eval "$(python3 - "$device" <<'PY'
import shlex, sys, tomllib
boot = tomllib.load(open(sys.argv[1] + "/boot.toml", "rb"))
v = {
    "cmdline_fixed": " ".join(boot["cmdline"]["args"]),
    "forbidden": " ".join(boot["cmdline"]["forbidden"]),
    "partition_size": boot["partition_size"],
    "rollback_index": boot["avb"].get("rollback_index", 0),
}
for k, val in v.items():
    print(f"{k}={shlex.quote(str(val))}")
PY
)"

echo "$donor_sha256  $donor" | sha256sum -c --quiet - || fail "$donor is not the pinned donor boot image"
script="$repo_root/$init_functions"
echo "$init_functions_sha256  $script" | sha256sum -c --quiet - || fail "$init_functions differs from the pinned copy"

gzip -t "$kernel" || fail "$kernel is not a gzip-compressed kernel Image"
[ "$(od -An -tx1 -N4 "$dtb" | tr -d ' ')" = d00dfeed ] || fail "$dtb is not a flattened device tree"

work=$(mktemp -d "${TMPDIR:-/var/tmp}/reatoll-boot.XXXXXX")
trap 'rm -rf "$work"' EXIT
umask 022
python3 "$unpack" --boot_img "$donor" --out "$work/in" --format mkbootimg >"$work/args"
echo "$donor_ramdisk_sha256  $work/in/ramdisk" | sha256sum -c --quiet - || fail "the donor ramdisk differs from the pinned one"

# The added archive: later files in the ramdisk replace earlier ones.
o="$work/overlay"
install -D -m 0644 "$script" "$o/init_functions.sh"
install -D -m 0644 "$shared/luma-ostree-boot.sh" "$o/usr/lib/luma/ostree-boot.sh"
install -D -m 0755 "$shared/hooks-extra/50-luma-ostree-default.sh" "$o/hooks-extra/50-luma-ostree-default.sh"
# The prepare-root the boot flow requires in the initramfs: the shared
# wrapper that execs the deployment's own binary through the deployment's
# loader, because the initramfs carries none of the binary's libraries.
install -D -m 0755 "$shared/ostree-prepare-root" "$o/usr/lib/ostree/ostree-prepare-root"
# The OSTree marker the shared resolver and init_functions.sh are gated on.
# The pmOS donor ramdisk does not carry it; later archive entries win, so
# the overlay adds it. Without the marker the resolver no-ops and the image
# would boot a fixed deployment, which the porting guide forbids.
install -D -m 0644 /dev/null "$o/etc/luma-fp6-ostree"
if [ -n "$debug" ]; then
  # Debug variant only: the release kernel has no console driver. Load
  # the USB serial module in the initramfs and route the console to it.
  mkdir -p "$o/usr/lib/modules"
  case "$g_serial" in
    *.zst) zstd -q -d -c "$g_serial" >"$o/usr/lib/modules/g_serial.ko" ;;
    *) install -D -m 0644 "$g_serial" "$o/usr/lib/modules/g_serial.ko" ;;
  esac
  cat >"$o/hooks-extra/51-reatoll-debug-console.sh" <<'HOOK'
#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Debug boot image variant only: start the USB serial console before the
# root filesystem is mounted, so a boot that never reaches the UI can
# still be followed and driven. Release boot images carry no console.
[ -e /usr/lib/modules/g_serial.ko ] || exit 0
insmod /usr/lib/modules/g_serial.ko 2>/dev/null || true
exit 0
HOOK
  chmod 0755 "$o/hooks-extra/51-reatoll-debug-console.sh"
fi

# 00755: GNU chmod keeps a directory's setgid bit (inherited from TMPDIR) under 0755.
find "$o" -type d -exec chmod 00755 {} +
find "$o" -exec touch -h -d @0 {} +
(cd "$o" && find . -mindepth 1 | LC_ALL=C sort | cpio --quiet --reproducible -o -H newc -R 0:0) | gzip -9n >"$work/overlay.cpio.gz"
cat "$work/in/ramdisk" "$work/overlay.cpio.gz" >"$work/ramdisk"

cmdline="$cmdline_fixed pmos_root_uuid=$root_uuid pmos_boot_uuid=$boot_uuid ostree=/ostree/root.a"
[ -z "$debug" ] || cmdline="$cmdline console=ttyGS0,115200"
for word in $forbidden; do
  case " $cmdline " in *" $word"*) fail "forbidden argument $word in: $cmdline" ;; esac
done

# Same header as the donor (version, offsets, page size, OS version); the
# ramdisk, the command line, the kernel and the DTB change.
python3 - "$work/args" "$work" "$cmdline" "$kernel" "$dtb" >"$work/mkargs" <<'PY'
import shlex, sys
args = shlex.split(open(sys.argv[1]).read())
work, cmdline, kernel, dtb = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
out, i = [], 0
while i < len(args):
    k, v = args[i], args[i + 1]
    i += 2
    if k == "--cmdline":
        v = cmdline
    elif k == "--ramdisk":
        v = work + "/ramdisk"
    elif k == "--kernel":
        v = kernel
    elif k == "--dtb":
        v = dtb
    out += [k, v]
print("\0".join(out), end="")
PY
mapfile -d '' mkargs <"$work/mkargs"
python3 "$mkbootimg" "${mkargs[@]}" --output "$work/boot.img"
# An unsigned AVB hash footer, as boot.toml [avb] describes. The salt is the
# image's digest, so a rebuild is byte-identical.
salt=$(sha256sum "$work/boot.img" | cut -d' ' -f1)
python3 "$avbtool" add_hash_footer --image "$work/boot.img" --partition_name boot \
  --partition_size "$partition_size" --algorithm NONE --hash_algorithm sha256 \
  --rollback_index "$rollback_index" --salt "$salt"

# Check the result the way the bootloader and the initramfs will see it.
python3 "$unpack" --boot_img "$work/boot.img" --out "$work/check" --format mkbootimg >"$work/check.args"
grep -Fq -- "--cmdline '$cmdline'" "$work/check.args" || fail "command line not in the image"
cmp -s "$work/check/kernel" "$kernel" && cmp -s "$work/check/dtb" "$dtb" || fail "kernel or DTB changed"
# Every archive in the ramdisk, in order, later entries replacing earlier ones.
# The donor ramdisk is a zstd cpio, the appended overlay a gzip cpio; the
# kernel unpacks both. Check the donor is a byte-exact prefix and parse the
# overlay archive (later files replace earlier ones).
python3 - "$work/check/ramdisk" "$work/in/ramdisk" "$script" "$shared/ostree-prepare-root" "${debug:-0}" <<'PY' || fail "the ramdisk lacks the OSTree boot pieces"
import gzip, sys
final = open(sys.argv[1], "rb").read()
donor = open(sys.argv[2], "rb").read()
assert final.startswith(donor), "the donor ramdisk is not the prefix"
data, files, i = gzip.decompress(final[len(donor):]), {}, 0
while i < len(data):
    if data[i:i + 6] != b"070701":
        i += 1
        continue
    h = [int(data[i + 6 + 8 * n:i + 14 + 8 * n], 16) for n in range(13)]
    mode, size, namesize = h[1], h[6], h[11]
    name = data[i + 110:i + 110 + namesize - 1].decode()
    start = (i + 110 + namesize + 3) & ~3
    files[name.lstrip("./")] = (mode, data[start:start + size])
    i = (start + size + 3) & ~3
script = open(sys.argv[3], "rb").read()
assert files["init_functions.sh"][1] == script, "init_functions.sh"
for name in ("hooks-extra/50-luma-ostree-default.sh",):
    assert files[name][0] & 0o111, name
assert "etc/luma-fp6-ostree" in files, "etc/luma-fp6-ostree"
if sys.argv[5] == "1":
    assert files["usr/lib/modules/g_serial.ko"][1][:4] == b"\x7fELF", "g_serial.ko"
    assert files["hooks-extra/51-reatoll-debug-console.sh"][0] & 0o111, "51-reatoll-debug-console.sh"
assert files["usr/lib/luma/ostree-boot.sh"][1], "ostree-boot.sh"
wrapper = open(sys.argv[4], "rb").read()
assert files["usr/lib/ostree/ostree-prepare-root"][0] & 0o111, "ostree-prepare-root"
assert files["usr/lib/ostree/ostree-prepare-root"][1] == wrapper, "ostree-prepare-root"
PY
python3 "$avbtool" verify_image --image "$work/boot.img" >/dev/null
[ "$(stat -c %s "$work/boot.img")" = "$partition_size" ] || fail "the image is not the boot partition's size"

install -D -m 0644 "$work/boot.img" "$output"
printf 'CMDLINE=%s\nBOOT_SHA256=%s\nDONOR_BOOT_SHA256=%s\nKERNEL_SHA256=%s\nDTB_SHA256=%s\nRAMDISK_OVERLAY_SHA256=%s\n' "$cmdline" \
  "$(sha256sum "$output" | cut -d' ' -f1)" "$donor_sha256" "$(sha256sum "$kernel" | cut -d' ' -f1)" \
  "$(sha256sum "$dtb" | cut -d' ' -f1)" \
  "$(sha256sum "$work/overlay.cpio.gz" | cut -d' ' -f1)"
