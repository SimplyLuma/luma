#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Build the Fairphone 6 kernel: the SimplyLuma/linux tag in
# devices/fairphone/fp6/device.toml [kernel], its config (a defconfig in that
# tree) with the tree's config_fragments merged over it, cross-compiled with
# clang/LLVM/LLD 22.1.8 and pahole 1.30 on Fedora 44 (docs/kernel.md).
#
# OUTPUT_DIR receives:
#   Image.gz  the kernel for the boot image (scripts/mobile/build-fp6-boot-image.sh --kernel)
#   dtb       the built DTB (build-fp6-boot-image.sh --dtb)
#   config    the merged configuration
#   android-gpu-admission.sha256
#             the kernel's Android GPU admission entry, empty unless
#             device.toml [kernel.android_gpu] admits these inputs
#             (scripts/kernel/fp6-android-gpu-admission.py); shipped by
#             kernel-modules-luma-fp6
#   modules/  stripped modules_install tree (scripts/packages/build-kernel-modules-luma-fp6.sh --tree)
#   obj/      the build tree; a second run with the same OUTPUT_DIR is incremental
#
# usage: build-fp6.sh [--source DIR] OUTPUT_DIR
#   --source  an unpacked tree of the tag (default: fetched and exported without
#             .git, so the kernel release carries no -g<commit> suffix)
#
# JOBS (default 16), KBUILD_BUILD_VERSION and KBUILD_BUILD_TIMESTAMP override
# the build defaults below.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
fail() { printf 'build-fp6: %s\n' "$*" >&2; exit 1; }

source_dir=""
while [ "$#" -gt 1 ]; do
  case "$1" in
    --source) source_dir=$(realpath -e "${2:?}"); shift 2 ;;
    *) sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2 ;;
  esac
done
[ "$#" -eq 1 ] || { sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2; }
# The admission record must match these inputs before anything is built.
python3 "$repo_root/scripts/kernel/fp6-android-gpu-admission.py" check || fail "restamp [kernel.android_gpu]"
mkdir -p "$1"
out=$(realpath -e "$1")

eval "$(python3 - "$repo_root/devices/fairphone/fp6/device.toml" <<'PY'
import shlex, sys, tomllib
k = tomllib.load(open(sys.argv[1], "rb"))["kernel"]
print(f"tag={shlex.quote(k['tag'])} release={shlex.quote(k['release'])} config={shlex.quote(k['config'])}")
print(f"dtb={shlex.quote(k['dtb'])} fragments=({' '.join(shlex.quote(f) for f in k.get('config_fragments', []))})")
PY
)"

if [ -z "$source_dir" ]; then
  source_dir="$out/src"
  if [ ! -f "$source_dir/Makefile" ]; then
    rm -rf "$out/linux.git" "$source_dir"
    git clone -q --depth 1 -b "$tag" https://gitlab.com/simplyluma/linux.git "$out/linux.git"
    mkdir "$source_dir"
    git -C "$out/linux.git" archive HEAD | tar -x -C "$source_dir"
    rm -rf "$out/linux.git"
  fi
fi
[ ! -e "$source_dir/.git" ] || fail "$source_dir is a git checkout; export it so the release has no -g<commit> suffix"
[ -f "$source_dir/$config" ] || fail "$source_dir has no $config (not the $tag tree)"
for fragment in "${fragments[@]}"; do
  [ -f "$source_dir/$fragment" ] || fail "$source_dir has no $fragment"
done

obj="$out/obj"
mkdir -p "$obj"
cd "$source_dir"
version=$(make -s kernelversion)
localversion=${release#"$version"}
[ "$version$localversion" = "$release" ] || fail "kernel $version cannot have release $release"
K=(make O="$obj" ARCH=arm64 LLVM=1 LOCALVERSION="$localversion"
   KBUILD_BUILD_USER=luma KBUILD_BUILD_HOST=kernel-cross
   KBUILD_BUILD_VERSION="${KBUILD_BUILD_VERSION:-2}"
   KBUILD_BUILD_TIMESTAMP="${KBUILD_BUILD_TIMESTAMP:-2026-11-09 00:00:00 UTC}")

cp "$config" "$obj/.config.base"
cp "$obj/.config.base" "$obj/.config.new"
for fragment in "${fragments[@]}"; do
  scripts/kconfig/merge_config.sh -m -O "$obj" "$obj/.config.new" "$source_dir/$fragment" >/dev/null
  mv "$obj/.config" "$obj/.config.new"
done
mv "$obj/.config.new" "$obj/.config"
"${K[@]}" -s olddefconfig
# Every option's effective fragment value must survive olddefconfig (no unmet
# dependencies), and a release's fragments may disagree only where
# release.fragment settles it (docs/kernel.md, "Release build").
(cd "$source_dir" && python3 -I "$repo_root/scripts/kernel/check-config-fragments.py" "$obj/.config" "${fragments[@]}") ||
  fail "config fragments do not hold"
[ "$("${K[@]}" -s kernelrelease)" = "$release" ] || fail "kernel release is not $release"

"${K[@]}" -j"${JOBS:-16}" vmlinuz.efi modules "$dtb"
rm -rf "$out/modules"
# Debug info stripped, as the Alpha 1 modules were; BTF stays.
"${K[@]}" INSTALL_MOD_STRIP=1 INSTALL_MOD_PATH="$out/modules" modules_install
rm -f "$out/modules/lib/modules/$release/build" "$out/modules/lib/modules/$release/source"
install -m 0644 "$obj/arch/arm64/boot/vmlinuz" "$out/Image.gz"
install -m 0644 "$obj/.config" "$out/config"
install -m 0644 "$obj/arch/arm64/boot/dts/$dtb" "$out/dtb"
admission=$(python3 "$repo_root/scripts/kernel/fp6-android-gpu-admission.py" emit \
  --source "$source_dir" --vmlinux "$obj/vmlinux" --output "$out/android-gpu-admission.sha256") ||
  fail "Android GPU admission"
inputs=$(python3 "$repo_root/scripts/kernel/fp6-android-gpu-admission.py" inputs)
{
  printf 'TAG=%s\nRELEASE=%s\n' "$tag" "$release"
  printf 'FRAGMENTS=%s\n' "${fragments[*]}"
  printf 'IMAGE_SHA256=%s\n' "$(sha256sum "$out/Image.gz" | cut -d' ' -f1)"
  printf 'CONFIG_SHA256=%s\n' "$(sha256sum "$out/config" | cut -d' ' -f1)"
  printf 'DTB_SHA256=%s\n' "$(sha256sum "$out/dtb" | cut -d' ' -f1)"
  printf 'SIGNING_CERT_SHA256=%s\n' "$(sha256sum "$obj/certs/signing_key.x509" | cut -d' ' -f1)"
  printf 'MODULE_COUNT=%s\n' "$(find "$out/modules/lib/modules/$release" -name '*.ko*' | wc -l)"
  printf '%s\n' "$inputs" "$admission"
} >"$out/manifest.env"
cat "$out/manifest.env"
