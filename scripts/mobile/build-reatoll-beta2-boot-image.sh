#!/usr/bin/env bash
# GENERATED FILE, do not edit by hand. Derived from
# scripts/mobile/build-reatoll-boot-image.sh by
# scripts/mobile/derive-reatoll-beta2-boot-builder.py; edit that generator and
# regenerate. Beta 2 re-base onto the proven on-phone v24 kernel, DTB and
# header readback. The official Beta 1 builder and its pins are unchanged.
# SPDX-License-Identifier: Apache-2.0
#
# Realme 6 Pro (reatoll) boot image: the pmOS donor boot image's ramdisk and
# header, the ported SM7125 kernel and the proven cam8-lineage DTB, and a
# command line that names no deployment.
#
# The donor (a pmOS reatoll boot image, kernel 7.3.3) supplies the ramdisk:
# a full postmarketOS initramfs whose modules belong to the donor kernel and
# are never loaded by the Luma kernel; every driver the boot needs before the
# root filesystem mounts is built into the SM7125 kernel. The pinned original
# ramdisk contains a dormant nested r.cpio with an unregistered remote-command
# loop. The registered cleaner removes only that entry; every retained newc
# entry stays byte-identical. One more cpio archive is appended after the
# cleaned donor ramdisk: scripts/mobile/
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
# --debug builds the development variant: it adds ACM to the existing NCM
# configfs gadget through the registered helper and routes the console to
# ttyGS0, so a boot that never reaches the UI can still be followed and driven
# over USB. The hash-pinned compressed Beta g_serial payload is retained for
# register compatibility, but is not insmodded because it would claim the sole
# UDC and exclude NCM. Release boot images carry no serial console; a --debug
# image is never the release image. This Beta builder accepts only the verified
# R13+R7 Beta 1.0 Image.gz, DTB and g_serial.ko.zst inputs. This generated
# Beta 2 variant instead pins the proven on-phone v24 kernel and DTB
# recorded below and requires --donor-cpio with --header-image.
#
# usage: build-reatoll-boot-image.sh --donor FILE --kernel FILE --dtb FILE --output FILE
#        [--debug --g-serial FILE]
#        --donor-cpio FILE --header-image FILE   (both required here)
# --donor-cpio is the reviewed raw donor ramdisk cpio, pinned by
# donor_cpio_sha256 below. --header-image supplies only the boot header
# fields, never ramdisk bytes, and is pinned by header_image_sha256.
#
# Needs AOSP's mkbootimg.py, unpack_bootimg.py and avbtool.py (MKBOOTIMG,
# UNPACK_BOOTIMG, AVBTOOL, default: on PATH), cpio, gzip, zstd and python3.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
device="$repo_root/devices/realme/reatoll"
shared="$repo_root/scripts/mobile/common/initramfs"
debug_helper=src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial
debug_hook=src/luma-reatoll-debug/initramfs/51-reatoll-debug-console.sh
debug_helper_sha256=3c21657c58502a29e293a2e1b4c4d6aba0db349b868b8b01c3c2ce66b7f6eb1a
debug_hook_sha256=600082f15c13deb25aaa05543aaf7f1aee7e0a9c1c15d96f4bb8d3fdcb8b722f
# Beta 2 re-base pins: the proven on-phone v24 kernel and DTB. Rationale
# and input hashes are recorded in simplyluma/STATE.md and in the build
# manifest next to the image.
beta_kernel_sha256=514b8bab45e26f01fa186374e2e59c967d3bc9e5c65eea2071d1516d125bafd8
beta_dtb_sha256=9ef2fa1959083325839836f1016889a8adac09220fa25c25156106d190dbfbd9
beta_g_serial_sha256=1294abdec7b2ba2d284f586ebc574e7293736d91f412a4366d313753341f2de1
ramdisk_cleaner=scripts/mobile/clean-reatoll-donor-ramdisk.py
fail() { printf 'build-reatoll-boot-image: %s\n' "$*" >&2; exit 1; }
# The generic phone userdata image's filesystems (scripts/mobile/build-phone-userdata.sh).
root_uuid=03797c05-cf87-4eda-adc4-6ce111baf2d3
boot_uuid=032D-57AD

# The donor pmOS boot image (kernel 7.3.3, cam8 lineage) and the pieces taken
# from it, pinned so a changed donor is an explicit decision.
donor_sha256=57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a
# This variant never reads the donor boot image, so the pin above is
# unused here. Header fields come only from the proven on-phone v24
# readback, pinned so a different header is an explicit edit.
header_image_sha256=6406bb15a29ca28e2330d0d1316d1806b4088f780521af4d3aec12831419b7de
donor_ramdisk_sha256=46946c93447b0a8b01765d27d2e7232421c4a95d79f2b5892c350d095a83f763
donor_cpio_sha256=70024c36676a1cf5725c6dc3df5560ebac11e8768e1c02ee488a70055f178078
clean_donor_cpio_sha256=05718d003b705d9f39be967800c64076839026e3ac230bbcfb636bb0ac36f7f8
clean_donor_ramdisk_sha256=19d980e7adcbbe4dbb3481b10e7e56ce5dc8f0645c4709c5a9618beedc61aa47
ramdisk_cleaner_sha256=15a97f65d0541e2f610c3d74913884097229934c2f6e00b1954e5a0554bf1f1b
init_functions=scripts/mobile/fp6-native-init-functions.sh
init_functions_sha256=46bdcf79081c76d9619ca2fdb6d94ff9e829090d4817de15e3ad24b50ced00c1

donor="" donor_cpio="" header_image="" kernel="" dtb="" output="" debug="" g_serial=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --donor) donor=$(realpath -e "${2:?}"); shift 2 ;;
    --donor-cpio) donor_cpio=$(realpath -e "${2:?}"); shift 2 ;;
    --header-image) header_image=$(realpath -e "${2:?}"); shift 2 ;;
    --kernel) kernel=$(realpath -e "${2:?}"); shift 2 ;;
    --dtb) dtb=$(realpath -e "${2:?}"); shift 2 ;;
    --output) output=${2:?}; shift 2 ;;
    --debug) debug=1; shift ;;
    --g-serial) g_serial=$(realpath -e "${2:?}"); shift 2 ;;
    *) sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2 ;;
  esac
done
[ -n "$kernel" ] && [ -n "$dtb" ] && [ -n "$output" ] || fail "missing arguments"
[ -z "$donor" ] || fail "this Beta 2 variant does not accept --donor"
[ -n "$donor_cpio" ] || fail "this Beta 2 variant requires --donor-cpio"
[ -n "$header_image" ] || fail "this Beta 2 variant requires --header-image"
[ ! -e "$output" ] || fail "refusing to replace existing output: $output"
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

if [ -n "$debug" ]; then
  helper="$repo_root/$debug_helper"
  hook="$repo_root/$debug_hook"
  [ -f "$helper" ] || fail "missing $debug_helper"
  [ -f "$hook" ] || fail "missing $debug_hook"
  echo "$debug_helper_sha256  $helper" | sha256sum -c --quiet - || \
    fail "debug helper differs from the pinned DBG-USB-SERIAL-01 source"
  echo "$debug_hook_sha256  $hook" | sha256sum -c --quiet - || \
    fail "debug hook differs from the pinned DBG-USB-SERIAL-01 source"
fi

echo "$donor_cpio_sha256  $donor_cpio" | sha256sum -c --quiet - || \
  fail "$donor_cpio is not the pinned raw donor ramdisk cpio"
echo "$header_image_sha256  $header_image" | sha256sum -c --quiet - || \
  fail "$header_image is not the pinned Beta 2 header image"
if [ -n "$debug" ]; then
  case "$g_serial" in
    *.zst) ;;
    *) fail "--g-serial must be the pinned compressed Beta g_serial.ko.zst" ;;
  esac
  echo "$beta_g_serial_sha256  $g_serial" | sha256sum -c --quiet - || \
    fail "g_serial differs from the pinned R13+R7 Beta 1.0 module"
  zstd -q -t "$g_serial" || fail "the pinned g_serial fails zstd verification"
fi
echo "$beta_kernel_sha256  $kernel" | sha256sum -c --quiet - || \
  fail "$kernel does not match the Beta 2 v24 kernel pin"
echo "$beta_dtb_sha256  $dtb" | sha256sum -c --quiet - || \
  fail "$dtb does not match the Beta 2 v24 DTB pin"
script="$repo_root/$init_functions"
echo "$init_functions_sha256  $script" | sha256sum -c --quiet - || fail "$init_functions differs from the pinned copy"
cleaner="$repo_root/$ramdisk_cleaner"
[ -f "$cleaner" ] || fail "missing $ramdisk_cleaner"
echo "$ramdisk_cleaner_sha256  $cleaner" | sha256sum -c --quiet - || fail "$ramdisk_cleaner differs from the pinned copy"

gzip -t "$kernel" || fail "$kernel is not a gzip-compressed kernel Image"
[ "$(od -An -tx1 -N4 "$dtb" | tr -d ' ')" = d00dfeed ] || fail "$dtb is not a flattened device tree"

work=$(mktemp -d "${TMPDIR:-/var/tmp}/reatoll-boot.XXXXXX")
trap 'rm -rf "$work"' EXIT
umask 022
# --header-image contributes only header fields, never ramdisk bytes.
python3 "$unpack" --boot_img "$header_image" --out "$work/in" --format mkbootimg >"$work/args"
cp "$donor_cpio" "$work/donor-original.cpio"
echo "$donor_cpio_sha256  $work/donor-original.cpio" | sha256sum -c --quiet - || fail "the uncompressed donor ramdisk differs from the pinned one"

# Remove only the reviewed dormant nested archive. The cleaner refuses any
# unexpected input or removed-payload hash and preserves every retained entry.
python3 "$cleaner" "$work/donor-original.cpio" "$work/donor-clean.cpio" >"$work/cleaner.env" || fail "the registered ramdisk cleaner rejected the donor"
echo "$clean_donor_cpio_sha256  $work/donor-clean.cpio" | sha256sum -c --quiet - || fail "the cleaned donor cpio differs from the pinned one"
zstd -q -19 -T1 --no-check -c "$work/donor-clean.cpio" >"$work/donor-clean.ramdisk"
echo "$clean_donor_ramdisk_sha256  $work/donor-clean.ramdisk" | sha256sum -c --quiet - || fail "the cleaned donor ramdisk differs from the pinned one"
zstd -q -t "$work/donor-clean.ramdisk" || fail "the cleaned donor ramdisk fails zstd verification"
cpio -it <"$work/donor-original.cpio" >"$work/donor-original.list" 2>/dev/null
cpio -it <"$work/donor-clean.cpio" >"$work/donor-clean.list" 2>/dev/null
grep -vx 'r.cpio' "$work/donor-original.list" >"$work/donor-expected-clean.list"
cmp -s "$work/donor-expected-clean.list" "$work/donor-clean.list" || fail "the cleaned donor entry list differs beyond r.cpio removal"
if grep -Fxq 'r.cpio' "$work/donor-clean.list"; then
  fail "the dormant nested archive remains in the cleaned donor"
fi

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
  # Debug variant only: decompress the pinned Beta legacy payload, but use the
  # registered configfs helper so ACM coexists with the existing NCM gadget.
  mkdir -p "$o/usr/lib/modules"
  zstd -q -d -c "$g_serial" >"$o/usr/lib/modules/g_serial.ko"
  grep -qF 'DBG-USB-SERIAL-01' "$repo_root/$debug_helper" || \
    fail 'debug register marker is missing from the helper'
  grep -qF 'DBG-USB-SERIAL-01' "$repo_root/$debug_hook" || \
    fail 'debug register marker is missing from the hook'
  grep -qF 'function_name=acm.GS0' "$repo_root/$debug_helper" || \
    fail 'registered configfs ACM function is missing'
  if grep -Eq '(^|[;[:space:]])insmod([[:space:]]|$)' "$repo_root/$debug_helper" "$repo_root/$debug_hook"; then
    fail 'legacy g_serial insmod is forbidden on the NCM coexistence path'
  fi
  install -D -m 0755 "$repo_root/$debug_helper" "$o/usr/libexec/luma-reatoll-debug-usb-serial"
  install -D -m 0755 "$repo_root/$debug_hook" "$o/hooks-extra/51-reatoll-debug-console.sh"
fi

# 00755: GNU chmod keeps a directory's setgid bit (inherited from TMPDIR) under 0755.
find "$o" -type d -exec chmod 00755 {} +
find "$o" -exec touch -h -d @0 {} +
(cd "$o" && find . -mindepth 1 | LC_ALL=C sort | cpio --quiet --reproducible -o -H newc -R 0:0) | gzip -9n >"$work/overlay.cpio.gz"
cat "$work/donor-clean.ramdisk" "$work/overlay.cpio.gz" >"$work/ramdisk"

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
# The cleaned donor ramdisk is a zstd cpio, the appended overlay a gzip cpio;
# the kernel unpacks both. Check the cleaned donor is a byte-exact prefix and
# parse the overlay archive (later files replace earlier ones).
python3 - "$work/check/ramdisk" "$work/donor-clean.ramdisk" "$script" "$shared/ostree-prepare-root" "${debug:-0}" "$repo_root/$debug_helper" "$repo_root/$debug_hook" <<'PY' || fail "the ramdisk lacks the OSTree boot pieces"
import gzip, sys
final = open(sys.argv[1], "rb").read()
clean_donor = open(sys.argv[2], "rb").read()
assert final.startswith(clean_donor), "the cleaned donor ramdisk is not the prefix"
data, files, i = gzip.decompress(final[len(clean_donor):]), {}, 0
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
    assert files["usr/libexec/luma-reatoll-debug-usb-serial"][0] & 0o111, "debug helper mode"
    assert files["usr/libexec/luma-reatoll-debug-usb-serial"][1] == open(sys.argv[6], "rb").read(), "debug helper bytes"
    assert files["hooks-extra/51-reatoll-debug-console.sh"][0] & 0o111, "51-reatoll-debug-console.sh"
    assert files["hooks-extra/51-reatoll-debug-console.sh"][1] == open(sys.argv[7], "rb").read(), "debug hook bytes"
assert files["usr/lib/luma/ostree-boot.sh"][1], "ostree-boot.sh"
wrapper = open(sys.argv[4], "rb").read()
assert files["usr/lib/ostree/ostree-prepare-root"][0] & 0o111, "ostree-prepare-root"
assert files["usr/lib/ostree/ostree-prepare-root"][1] == wrapper, "ostree-prepare-root"
PY
python3 "$avbtool" verify_image --image "$work/boot.img" >/dev/null
[ "$(stat -c %s "$work/boot.img")" = "$partition_size" ] || fail "the image is not the boot partition's size"

install -D -m 0644 "$work/boot.img" "$output"
printf 'CMDLINE=%s\nBOOT_SHA256=%s\nHEADER_IMAGE_PIN_SHA256=%s\nKERNEL_SHA256=%s\nDTB_SHA256=%s\nDONOR_RAMDISK_SHA256=%s\nDONOR_CPIO_SHA256=%s\nCLEAN_DONOR_RAMDISK_SHA256=%s\nCLEAN_DONOR_CPIO_SHA256=%s\nRAMDISK_CLEANER_SHA256=%s\nRAMDISK_OVERLAY_SHA256=%s\n' "$cmdline" \
  "$(sha256sum "$output" | cut -d' ' -f1)" "$header_image_sha256" "$(sha256sum "$kernel" | cut -d' ' -f1)" \
  "$(sha256sum "$dtb" | cut -d' ' -f1)" "$donor_ramdisk_sha256" "$donor_cpio_sha256" \
  "$(sha256sum "$work/donor-clean.ramdisk" | cut -d' ' -f1)" \
  "$(sha256sum "$work/donor-clean.cpio" | cut -d' ' -f1)" \
  "$(sha256sum "$cleaner" | cut -d' ' -f1)" "$(sha256sum "$work/overlay.cpio.gz" | cut -d' ' -f1)"
if [ -n "$debug" ]; then
  printf 'G_SERIAL_INPUT_SHA256=%s\nG_SERIAL_PAYLOAD_SHA256=%s\nDEBUG_HELPER_SHA256=%s\nDEBUG_HOOK_SHA256=%s\n' \
    "$(sha256sum "$g_serial" | cut -d' ' -f1)" \
    "$(sha256sum "$o/usr/lib/modules/g_serial.ko" | cut -d' ' -f1)" \
    "$(sha256sum "$repo_root/$debug_helper" | cut -d' ' -f1)" \
    "$(sha256sum "$repo_root/$debug_hook" | cut -d' ' -f1)"
fi
printf 'INPUT_MODE=donor-cpio\nHEADER_IMAGE=%s\nHEADER_IMAGE_SHA256=%s\nDONOR_CPIO_INPUT=%s\nDONOR_CPIO_INPUT_SHA256=%s\n' \
  "$header_image" "$(sha256sum "$header_image" | cut -d' ' -f1)" \
  "$donor_cpio" "$(sha256sum "$donor_cpio" | cut -d' ' -f1)"
printf 'KERNEL_PIN_SHA256=%s\nDTB_PIN_SHA256=%s\nFLASH_CANDIDATE=false\nHARDWARE_GATE_PASSED=false\nPHONE_ACCESSED=false\n' \
  "$beta_kernel_sha256" "$beta_dtb_sha256"
if [ -n "$debug" ]; then
  printf 'G_SERIAL_PIN_SHA256=%s\n' "$beta_g_serial_sha256"
fi
