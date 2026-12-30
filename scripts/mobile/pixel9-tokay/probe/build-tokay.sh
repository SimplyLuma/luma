#!/usr/bin/env bash
# Build the Pixel 9$ (comet) read-only display probe on luma-build:
# kernel (branch luma/comet-m0) with the probe DTB embedded and a busybox
# initramfs, legacy-LZ4, Android boot header v4 with no ramdisk, and an AVB
# hash footer at the stock 64 MiB boot size (AOSP test key, stock rollback
# index). For `fastboot boot` only; never flashed.
# Run as: luma-heavy bash build-comet-probe.sh <probe-dir> <out-dir>
set -euo pipefail
PROBE=$(cd "$1" && pwd)
OUT=$2
F=/mnt/luma-secondary/luma-build/pixel9-fold
SRC=$F/source/linux-zumapro
BRANCH=${PROBE_BRANCH:-luma/comet-m0}
W=${PROBE_W:-/dev/shm/pixel9-fold-build}
BB=$F/inputs/busybox
MKBOOTIMG=$F/inputs/aosp-mkbootimg/mkbootimg.py
AVBTOOL=$F/inputs/tools/avbtool.py
KEY=$F/inputs/testkey_rsa4096.pem
DTB=${PROBE_DTB:-zumapro-comet-probe}
ROLLBACK=1791158400   # stock comet cp3a.261005.005 boot.img
BOOT_BYTES=67108864
CMDLINE=${PROBE_CMDLINE:-'reboot=warm panic=10 rdinit=/init loglevel=7 printk.time=1 clk_ignore_unused pd_ignore_unused'}

[ ! -e "$OUT" ] || { echo "refusing to replace $OUT"; exit 1; }
for f in "$BB" "$MKBOOTIMG" "$AVBTOOL" "$KEY" "$PROBE/init" "$PROBE/check-image-start.py" "$PROBE/11-luma-image-guard.sh"; do [ -f "$f" ] || { echo "missing $f"; exit 1; }; done

rm -rf "$W"; mkdir -p "$W"
trap 'rm -rf "$W"' EXIT
git clone -q --no-hardlinks --branch "$BRANCH" "$SRC" "$W/src"
COMMIT=$(git -C "$W/src" rev-parse HEAD)

clang --target=aarch64-linux-gnu -O2 -nostdlib -static -ffreestanding -fno-stack-protector -fuse-ld=lld \
  -o "$W/reboot-bootloader" "$PROBE/reboot-bootloader.c"
if [ -n "${PROBE_INITRAMFS_DIR:-}" ]; then
  # Luma boot: an existing initramfs tree (e.g. the FP6 pmOS initramfs) as is
  cp -a "$PROBE_INITRAMFS_DIR" "$W/initramfs-root"
  # Tripwire, for one release more: a patterned file that sorts first in the
  # archive and lies over Image offset 0x1800000. Up to arm10 the kernel wrote
  # page-table entries there at every start (map_fdt() with a device tree inside
  # the Image, patch 0023) and hit whatever start-up file it held. The hook
  # checksums it on the phone and logs "luma-image-guard: untouched" or CHANGED.
  python3 -I - "$W/initramfs-root/.luma-clobber-guard" "${PROBE_GUARD_BYTES:-2097152}" <<'PY'
import hashlib, sys
n = int(sys.argv[2])
data = bytes((i ^ (i >> 8) ^ (i >> 16) ^ 0x5a) & 0xff for i in range(n))
open(sys.argv[1], "wb").write(data)
open(sys.argv[1] + ".sums", "w").write("".join(
    hashlib.sha256(data[o:o + 0x10000]).hexdigest() + "\n" for o in range(0, n, 0x10000)))
PY
  install -m 755 "$PROBE/11-luma-image-guard.sh" "$W/initramfs-root/hooks/"
  echo "$W/initramfs-root" >"$W/initramfs.src"
else
  echo "$W/initramfs.list" >"$W/initramfs.src"
fi
cat >"$W/initramfs.list" <<EOF
dir /dev 0755 0 0
nod /dev/console 0600 0 0 c 5 1
dir /bin 0755 0 0
file /bin/busybox $BB 0755 0 0
file /init $PROBE/init 0755 0 0
file /bin/reboot-bootloader $W/reboot-bootloader 0755 0 0
dir /proc 0755 0 0
dir /sys 0755 0 0
dir /run 0755 0 0
EOF

export SOURCE_DATE_EPOCH=$(git -C "$W/src" show -s --format=%ct HEAD)
export KBUILD_BUILD_TIMESTAMP="@$SOURCE_DATE_EPOCH" KBUILD_BUILD_USER=luma KBUILD_BUILD_HOST=comet-builder KBUILD_BUILD_VERSION=1
M="make -C $W/src O=$W/build ARCH=arm64 LLVM=1"
$M -s zumapro_defconfig
C="$W/src/scripts/config --file $W/build/.config"
$C --enable LUMA_EMBEDDED_DTB --enable EFI --enable CMDLINE_FORCE --set-str CMDLINE "$CMDLINE" \
   --set-str INITRAMFS_SOURCE "$(cat "$W/initramfs.src")" \
   --enable DEVMEM --enable STRICT_DEVMEM --disable IO_STRICT_DEVMEM --enable DEBUG_FS --enable DEBUG_FS_ALLOW_ALL
if [ -n "${PROBE_INITRAMFS_DIR:-}" ]; then
  # NONE by default: the Pixel bootloader's legacy-LZ4 decoder corrupts blocks of
  # already-compressed data (they expand), so let the outer LZ4 compress the cpio.
  if [ "${PROBE_INITRAMFS_COMP:-NONE}" = NONE ]; then
    $C --enable INITRAMFS_COMPRESSION_NONE
  else
    $C --enable INITRAMFS_COMPRESSION_$PROBE_INITRAMFS_COMP --disable INITRAMFS_COMPRESSION_NONE
  fi
else
  $C --enable INITRAMFS_COMPRESSION_NONE
fi
# extra Kconfig edits, e.g. "--enable DRM_EXYNOS --enable SECURITY_SELINUX"
[ -n "${PROBE_EXTRA_CONFIG:-}" ] && $C $PROBE_EXTRA_CONFIG
$M -s olddefconfig
for want in CONFIG_LUMA_EMBEDDED_DTB=y CONFIG_EFI_STUB=y CONFIG_CMDLINE_FORCE=y CONFIG_DEVMEM=y CONFIG_DEBUG_FS=y \
            "CONFIG_CMDLINE=\"$CMDLINE\"" CONFIG_IO_STRICT_DEVMEM; do
  case $want in
    *=*) grep -Fqx "$want" "$W/build/.config" || { echo "config missing: $want"; exit 1; } ;;
    *) ! grep -q "^$want=y" "$W/build/.config" || { echo "config must be off: $want"; exit 1; } ;;
  esac
done

$M -s -j"${JOBS:-16}" dtbs
mkdir -p "$W/build/luma"
cp "$W/build/arch/arm64/boot/dts/exynos/google/$DTB.dtb" "$W/build/luma/embedded.dtb"

# Optional modules (PROBE_MODULES="exynosdrm ..."): built first, packed into
# the initramfs at /lib/luma with their dependencies, in load order.
if [ -n "${PROBE_MODULES:-}" ]; then
  # modpost needs vmlinux; link once without modules, then relink below
  $M -s -j"${JOBS:-16}" Image
  $M -s -j"${JOBS:-16}" modules
  order="$W/modorder"; : >"$order"
  add_mod() {
    local ko; ko=$(find "$W/build" -name "$1.ko" -print -quit)
    [ -n "$ko" ] || { echo "module $1 not built"; exit 1; }
    grep -qx "$ko" "$order" && return 0
    local d; for d in $(modinfo -F depends "$ko" | tr , ' '); do add_mod "$d"; done
    echo "$ko" >>"$order"
  }
  for m in $PROBE_MODULES; do add_mod "$m"; done
  echo "dir /lib 0755 0 0" >>"$W/initramfs.list"
  echo "dir /lib/luma 0755 0 0" >>"$W/initramfs.list"
  : >"$W/load-order"
  while read -r ko; do
    echo "file /lib/luma/$(basename "$ko") $ko 0644 0 0" >>"$W/initramfs.list"
    basename "$ko" >>"$W/load-order"
  done <"$order"
  echo "file /lib/luma/load-order $W/load-order 0644 0 0" >>"$W/initramfs.list"
  echo "modules: $(tr '\n' ' ' <"$W/load-order")"
  if [ -n "${PROBE_INITRAMFS_DIR:-}" ]; then
    # Luma boot: the modules go to /luma-fold/modules for hook 83 to load
    mkdir -p "$W/initramfs-root/luma-fold/modules"
    while read -r ko; do
      install -m 644 "$ko" "$W/initramfs-root/luma-fold/modules/"
      llvm-strip --strip-debug "$W/initramfs-root/luma-fold/modules/$(basename "$ko")"
    done <"$order"
    install -m 644 "$W/load-order" "$W/initramfs-root/luma-fold/modules/load-order"
  fi
fi
$M -s -j"${JOBS:-16}" Image
IMG=$W/build/arch/arm64/boot/Image
if [ -n "${PROBE_INITRAMFS_DIR:-}" ]; then
  python3 -I - "$IMG" "${PROBE_GUARD_ZONE:-0x17f0000:0x1840000}" <<'PY'
import sys
img = open(sys.argv[1], "rb").read()
lo, hi = (int(x, 16) for x in sys.argv[2].split(":"))
n = b".luma-clobber-guard\0"; hits = []; i = img.find(n)
while i != -1:
    if i >= 110 and img[i - 110:i - 104] == b"070701": hits.append(i)
    i = img.find(n, i + 1)
if len(hits) != 1: raise SystemExit(f"clobber guard entries: {len(hits)}, want 1")
i = hits[0]
size = int(img[i - 110 + 54:i - 110 + 62], 16)
d = i + len(n); d += (-(d - (i - 110))) % 4
print(f"clobber guard data at Image {d:#x}..{d + size:#x}, zone {lo:#x}..{hi:#x}")
if not (d <= lo and d + size >= hi): raise SystemExit("clobber guard does not cover the zone")
PY
fi

python3 -I - "$IMG" "$W/build/luma/embedded.dtb" "$([ -n "${PROBE_INITRAMFS_DIR:-}" ] || echo "$PROBE/init")" <<'PY'
import sys, pathlib
img = pathlib.Path(sys.argv[1]).read_bytes()
for p in sys.argv[2:]:
    if not p:
        continue
    n = img.count(pathlib.Path(p).read_bytes())
    if n != 1: raise SystemExit(f"{p}: embedded {n} times, want 1")
if img[:2] != b"MZ" or img[0x38:0x3c] != b"ARMd": raise SystemExit("arm64 PE/EFI header missing")
# The embedded DTB sits inside one 2 MiB block of the Image. One that crossed
# a 2 MiB boundary was overwritten by the kernel itself (before patch 0023) and
# died in early boot before ramoops. Kept as a second safety.
dtb = pathlib.Path(sys.argv[2]).read_bytes(); o = img.find(dtb)
if len(dtb) > 0x40000: raise SystemExit(f"embedded DTB is {len(dtb):#x} bytes, over 256 KiB")
if o // 0x200000 != (o + len(dtb) - 1) // 0x200000:
    raise SystemExit(f"embedded DTB at {o:#x}..{o + len(dtb):#x} straddles a 2 MiB boundary of the Image")
print(f"embedded DTB at {o:#x}, {len(dtb):#x} bytes, inside one 2 MiB block")
print("image checks ok")
PY
# The kernel must not write over its own Image at start: start this one in an
# emulator, as it is, and compare the memory with the file.
python3 -I "$PROBE/check-image-start.py" "$IMG"
fdtget -t s "$W/build/luma/embedded.dtb" / model | grep -q '^Pixel 9$'

mkdir -p "$W/pkg"
# Boot patch level: the bootloader hands it to the TEE (Trusty KeyMint boot_patchlevel), and
# Google's RKP server requires a valid YYYY-MM-DD. PROBE_BOOT_PATCH=auto (the arm2+ default) is the
# first day of this build's month in UTC, so it follows every rebuild and can't drift. An explicit
# YYYY-MM-DD overrides it; empty leaves the image without one (bootloader reports 20000000).
if [ "${PROBE_BOOT_PATCH:-}" = auto ]; then PROBE_BOOT_PATCH=$(date -u +%Y-%m-01); fi
case "${PROBE_BOOT_PATCH:-}" in ""|[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]) ;; *) echo "bad PROBE_BOOT_PATCH" >&2; exit 1;; esac
lz4 -q -l -12 -f "$IMG" "$W/pkg/Image.lz4"
python3 "$MKBOOTIMG" --header_version 4 --kernel "$W/pkg/Image.lz4" ${PROBE_BOOT_PATCH:+--os_patch_level ${PROBE_BOOT_PATCH%-*}} --output "$W/pkg/inner.img"
cp "$W/pkg/inner.img" "$W/pkg/boot.img"
python3 -I "$AVBTOOL" add_hash_footer --image "$W/pkg/boot.img" --partition_name boot \
  --partition_size $BOOT_BYTES --key "$KEY" --algorithm SHA256_RSA4096 \
  --rollback_index $ROLLBACK ${PROBE_BOOT_PATCH:+--prop com.android.build.boot.security_patch:$PROBE_BOOT_PATCH} --internal_release_string 'Luma comet probe ${PROBE_VERSION:-v1}; AOSP test key; RAM only'
python3 -I "$AVBTOOL" info_image --image "$W/pkg/boot.img" >"$W/pkg/avb-info.txt"
python3 -I "$AVBTOOL" verify_image --image "$W/pkg/boot.img" --key "$KEY" >"$W/pkg/avb-verify.txt" 2>&1
[ "$(stat -c %s "$W/pkg/boot.img")" = $BOOT_BYTES ]

mkdir -p "$OUT"
cp "$W/pkg/boot.img" "$W/pkg/avb-info.txt" "$W/pkg/avb-verify.txt" "$W/build/.config" "$OUT/"
cp "$W/build/luma/embedded.dtb" "$OUT/$DTB.dtb"
cp "$PROBE/init" "$OUT/init"
{
  echo "KIND=comet-boot-probe-${PROBE_VERSION:-v1}"
  echo "LINUX_BRANCH=$BRANCH"
  echo "LINUX_COMMIT=$COMMIT"
  echo "EMBEDDED_DTB=$DTB"
  echo "CMDLINE=$CMDLINE"
  echo "IMAGE_BYTES=$(stat -c %s "$IMG")"
  echo "IMAGE_SHA256=$(sha256sum "$IMG" | cut -d' ' -f1)"
  echo "DTB_SHA256=$(sha256sum "$OUT/$DTB.dtb" | cut -d' ' -f1)"
  echo "INIT_SHA256=$(sha256sum "$PROBE/init" | cut -d' ' -f1)"
  echo "BUSYBOX_SHA256=$(sha256sum "$BB" | cut -d' ' -f1)"
  echo "INNER_BYTES=$(stat -c %s "$W/pkg/inner.img")"
  echo "BOOT_SHA256=$(sha256sum "$OUT/boot.img" | cut -d' ' -f1)"
  echo "AVB_KEY=AOSP testkey_rsa4096"
  echo "AVB_ROLLBACK_INDEX=$ROLLBACK"
  echo "MODULES=$(tr '\n' ' ' <"$W/load-order" 2>/dev/null)"
  echo "RAM_BOOT_ONLY=true"
} >"$OUT/manifest.env"
cat "$OUT/manifest.env"
