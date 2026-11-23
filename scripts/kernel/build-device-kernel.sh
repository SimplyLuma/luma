#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Build a device's Luma kernel (docs/kernel.md): the SimplyLuma/linux tag in
# devices/<vendor>/<codename>/device.toml [kernel], its config (a path in that
# tree, usually arch/arm64/configs/defconfig) with the config_fragments (paths
# in that tree, luma/config/<family>.fragment) merged over it in order,
# cross-compiled with LLVM. For devices on the Luma base; the transitional
# kernels keep their own scripts (build-fp6.sh, configure-*.sh).
#
# OUTPUT_DIR receives:
#   Image.gz      the kernel for the boot image
#   dtb           the device's DTB ([kernel] dtb)
#   config        the merged configuration
#   modules/      stripped modules_install tree (lib/modules/<release>)
#   manifest.env  TAG, RELEASE, the SHA-256 of each output, KERNEL_NOTES_SHA256
#                 (what /sys/kernel/notes reads on the running kernel)
#   obj/          the build tree; a second run with the same OUTPUT_DIR is incremental
#
# usage: build-device-kernel.sh --device VENDOR/CODENAME [--source DIR] OUTPUT_DIR
#   --source  an unpacked tree of the tag (default: the tag fetched and
#             exported without .git, so the release has no -g<commit> suffix)
#
# JOBS (default 16), KBUILD_BUILD_VERSION and KBUILD_BUILD_TIMESTAMP override
# the build defaults below. Needs clang/LLD/llvm-objcopy, make, git and python3.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
fail() { printf 'build-device-kernel: %s\n' "$*" >&2; exit 1; }
usage() { sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2; }

device="" source_dir=""
while [ "$#" -gt 1 ]; do
  case "$1" in
    --device) device=${2:?}; shift 2 ;;
    --source) source_dir=$(realpath -e "${2:?}"); shift 2 ;;
    *) usage ;;
  esac
done
[ "$#" -eq 1 ] && [ -n "$device" ] || usage
manifest="$repo_root/devices/$device/device.toml"
[ -f "$manifest" ] || fail "no $manifest"
mkdir -p "$1"
out=$(realpath -e "$1")

eval "$(python3 - "$manifest" "$repo_root/socs" <<'PY'
import shlex, sys, tomllib
dev = tomllib.load(open(sys.argv[1], "rb"))
k = dev["kernel"]
for key in ("source_lock", "distribution", "patches", "dtb_overlays"):
    if key in k:
        sys.exit(f"[kernel] {key}: not a Luma-base kernel; use the device's own build script")
soc = tomllib.load(open(f"{sys.argv[2]}/{dev['soc']}/soc.toml", "rb"))
print(f"tag={shlex.quote(k['tag'])} release={shlex.quote(k['release'])} config={shlex.quote(k['config'])}")
print(f"dtb={shlex.quote(k['dtb'])} repository={shlex.quote(soc['kernel']['repository'])}")
print(f"fragments=({' '.join(shlex.quote(f) for f in k.get('config_fragments', []))})")
PY
)" || fail "cannot read $manifest"

if [ -z "$source_dir" ]; then
  source_dir="$out/src"
  if [ ! -f "$source_dir/Makefile" ]; then
    rm -rf "$out/linux.git" "$source_dir"
    git clone -q --depth 1 -b "$tag" "$repository.git" "$out/linux.git"
    mkdir "$source_dir"
    git -C "$out/linux.git" archive HEAD | tar -x -C "$source_dir"
    rm -rf "$out/linux.git"
  fi
fi
[ ! -e "$source_dir/.git" ] || fail "$source_dir is a git checkout; export it so the release has no -g<commit> suffix"
[ -f "$source_dir/$config" ] || fail "$source_dir has no $config (not the $tag tree)"
for fragment in "${fragments[@]}"; do
  [ -f "$source_dir/$fragment" ] || fail "$source_dir has no $fragment (not the $tag tree)"
done

obj="$out/obj"
mkdir -p "$obj"
cd "$source_dir"
version=$(make -s kernelversion)
localversion=${release#"$version"}
[ "$version$localversion" = "$release" ] || fail "kernel $version cannot have release $release"
K=(make O="$obj" ARCH=arm64 LLVM=1 LOCALVERSION="$localversion"
   KBUILD_BUILD_USER=luma KBUILD_BUILD_HOST=kernel-cross
   KBUILD_BUILD_VERSION="${KBUILD_BUILD_VERSION:-1}"
   KBUILD_BUILD_TIMESTAMP="${KBUILD_BUILD_TIMESTAMP:-2026-11-22 00:00:00 UTC}")

cp "$config" "$obj/.config.new"
for fragment in "${fragments[@]}"; do
  scripts/kconfig/merge_config.sh -m -O "$obj" "$obj/.config.new" "$fragment" >/dev/null
  mv "$obj/.config" "$obj/.config.new"
done
mv "$obj/.config.new" "$obj/.config"
"${K[@]}" -s olddefconfig
# Every fragment assignment must survive olddefconfig (no unmet dependencies).
for fragment in "${fragments[@]}"; do
  grep -E '^(CONFIG_[A-Z0-9_]+=|# CONFIG_[A-Z0-9_]+ is not set)' "$fragment" | while IFS= read -r line; do
    grep -qxF -- "$line" "$obj/.config" || fail "$fragment: '$line' did not survive olddefconfig"
  done
done
[ "$("${K[@]}" -s kernelrelease)" = "$release" ] || fail "kernel release is not $release"

"${K[@]}" -j"${JOBS:-16}" Image.gz modules "$dtb"
rm -rf "$out/modules"
"${K[@]}" INSTALL_MOD_STRIP=1 INSTALL_MOD_PATH="$out/modules" modules_install
rm -f "$out/modules/lib/modules/$release/build" "$out/modules/lib/modules/$release/source"
install -m 0644 "$obj/arch/arm64/boot/Image.gz" "$out/Image.gz"
install -m 0644 "$obj/arch/arm64/boot/dts/$dtb" "$out/dtb"
install -m 0644 "$obj/.config" "$out/config"
# /sys/kernel/notes is the vmlinux .notes section (build ID and the rest).
llvm-objcopy -O binary --only-section=.notes "$obj/vmlinux" "$obj/notes.bin"
[ -s "$obj/notes.bin" ] || fail "vmlinux has no .notes section"
{
  printf 'TAG=%s\nRELEASE=%s\nDEVICE=%s\n' "$tag" "$release" "$device"
  printf 'FRAGMENTS=%s\n' "${fragments[*]}"
  printf 'IMAGE_SHA256=%s\n' "$(sha256sum "$out/Image.gz" | cut -d' ' -f1)"
  printf 'CONFIG_SHA256=%s\n' "$(sha256sum "$out/config" | cut -d' ' -f1)"
  printf 'DTB_SHA256=%s\n' "$(sha256sum "$out/dtb" | cut -d' ' -f1)"
  printf 'KERNEL_NOTES_SHA256=%s\n' "$(sha256sum "$obj/notes.bin" | cut -d' ' -f1)"
  printf 'MODULE_COUNT=%s\n' "$(find "$out/modules/lib/modules/$release" -name '*.ko*' | wc -l)"
} >"$out/manifest.env"
cat "$out/manifest.env"
