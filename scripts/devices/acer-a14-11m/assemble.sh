#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Acer Aspire 14 AI (A14-11M) install medium, step 2: respin the ARM nightly
# installer ISO. Adds /images/acer-a14-11m (kernel, device tree, overlay
# initrd with the kernel's modules, the A14-11M kickstart sections and
# helpers) and /luma-a14-11m (offline delta, a copy of the signed device
# repository that holds KERNEL_RPM), rewrites
# GRUB (ISO and EFI partition) and appends a 64 MiB EFI partition so the
# stick has room for support logs. No firmware is on the medium: the
# installer copies the owner's from the laptop's Windows partition.
# usage: assemble.sh WORKDIR BASE_ISO KERNEL_RPM DEVICE_REPO OUTPUT_ISO
set -euo pipefail
W=$(realpath -e "$1"); ISO=$(realpath -e "$2"); RPM=$(realpath -e "$3"); REPO=$(realpath -e "$4"); OUT=$5
cmp "$RPM" "$REPO/Packages/$(basename "$RPM")"
[ -s "$REPO/repodata/repomd.xml.asc" ] && [ -s "$REPO/RPM-GPG-KEY-luma-os-release" ]
S=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SYS=$S/system
D=$W/derive; T=$D/tree
N=$(cat "$D/DERIVED-COMMIT"); BASE=$(cat "$D/BASE-COMMIT"); K=$(cat "$D/KERNEL-RELEASE")
A=$W/isoadd; O=$W/iso-orig; V=$W/overlay
rm -rf "$A" "$V" "$O"; mkdir -p "$A/acer-a14-11m" "$A/luma-a14-11m/device-repo" "$O"
date -u +"assemble: start %FT%TZ"

# Originals from the base ISO.
xorriso -osirrox on -indev "$ISO" -extract /EFI/BOOT/grub.cfg "$O/grub.cfg" \
  -extract /images/efiboot.img "$O/efiboot.img" -extract /images/install.img "$O/install.img" 2>/dev/null
chmod u+w "$O"/*
unsquashfs -q -d "$O/ks-x" "$O/install.img" usr/share/anaconda/interactive-defaults.ks usr/share/luma-installer-atlas/media.env >/dev/null
rm -f "$O/install.img"
grep -q '^%pre' "$O/ks-x/usr/share/anaconda/interactive-defaults.ks"

# Boot files: the derived tree's kernel and device tree (same bytes as the RPM).
cp "$T/usr/lib/modules/$K/vmlinuz" "$A/acer-a14-11m/vmlinuz"
cp "$T/usr/lib/modules/$K/devicetree" "$A/acer-a14-11m/x1p42100-acer-aspire-14-ai.dtb"
chmod 0644 "$A/acer-a14-11m"/*

# Overlay initrd: the kernel's modules for the initrd (symlink) and, through
# /updates (20-apply-live-updates.sh), for stage 2; kickstart and helpers.
mkdir -p "$V/updates/usr/lib/modules" "$V/usr/lib/modules" "$V/updates/usr/share/anaconda" "$V/updates/usr/libexec/luma"
rsync -a --exclude initramfs.img --exclude vmlinuz --exclude devicetree --exclude dtb --exclude System.map \
  "$T/usr/lib/modules/$K/" "$V/updates/usr/lib/modules/$K/"
ln -s "/updates/usr/lib/modules/$K" "$V/usr/lib/modules/$K"
cat "$O/ks-x/usr/share/anaconda/interactive-defaults.ks" "$S/a14-pre.ks" "$S/a14-post.ks" \
  > "$V/updates/usr/share/anaconda/interactive-defaults.ks"
install -m 0755 "$SYS/luma-acer-a14-firmware" "$S/luma-a14-support-log" "$V/updates/usr/libexec/luma/"
(cd "$V" && find . -mindepth 1 | LC_ALL=C sort | cpio -o -H newc --quiet -R 0:0 | zstd -q -10 -T16) > "$A/acer-a14-11m/a14-overlay.img"

# Payload for the %post.
cp "$D/a14-11m.delta" "$A/luma-a14-11m/a14-11m.delta"
echo "$N" > "$A/luma-a14-11m/DERIVED-COMMIT"
echo "$BASE" > "$A/luma-a14-11m/BASE-COMMIT"
echo "$K" > "$A/luma-a14-11m/KERNEL-RELEASE"
cp -a "$REPO/Packages" "$REPO/repodata" "$A/luma-a14-11m/device-repo/"
cp "$REPO/RPM-GPG-KEY-luma-os-release" "$A/luma-a14-11m/"
install -m 0644 "$S/luma-acer-a14-11m.repo" "$A/luma-a14-11m/luma-acer-a14-11m.repo"
(cd "$A/luma-a14-11m" && find . -type f ! -name SHA256SUMS | LC_ALL=C sort | xargs sha256sum > SHA256SUMS)

# GRUB on the ISO file system, in the El Torito EFI image and in a larger
# appended EFI partition (same files; the free space takes support logs).
python3 "$S/make-grub.py" "$O/grub.cfg" "$A/grub.cfg" > /dev/null
cp "$O/efiboot.img" "$A/efiboot.img"
mcopy -o -i "$A/efiboot.img" "$A/grub.cfg" ::/EFI/BOOT/grub.cfg
mtype -i "$A/efiboot.img" ::/EFI/BOOT/grub.cfg | cmp - "$A/grub.cfg"
E=$A/efipart.img; rm -f "$E"; truncate -s 64M "$E"
mkfs.fat -F 16 -n ANACONDA "$E" >/dev/null
x=$A/efi-x; rm -rf "$x"; mkdir "$x"
mcopy -s -i "$A/efiboot.img" '::/*' "$x/"
mcopy -s -i "$E" "$x"/* ::/
rm -rf "$x"
mtype -i "$E" ::/EFI/BOOT/grub.cfg | cmp - "$A/grub.cfg"
mmd -i "$E" ::/luma-logs
mdir -i "$E" ::/EFI/BOOT

rm -f "$OUT"
xorriso -indev "$ISO" -outdev "$OUT" \
  -map "$A/grub.cfg" /EFI/BOOT/grub.cfg \
  -map "$A/efiboot.img" /images/efiboot.img \
  -map "$A/acer-a14-11m" /images/acer-a14-11m \
  -map "$A/luma-a14-11m" /luma-a14-11m \
  -boot_image any replay \
  -append_partition 2 0xef "$E" 2>&1 | tail -5
(cd "$(dirname "$OUT")" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")
date -u +"assemble: done %FT%TZ"
