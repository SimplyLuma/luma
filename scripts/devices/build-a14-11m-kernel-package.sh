#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# devices/acer/a14-11m/device.toml [kernel] build: kernel-acer-a14-11m from
# the SimplyLuma/linux tag [kernel] tag names (purwa family: Linux 7.3, the
# Snapdragon X Purwa patch set and the A14-11M device tree) with the tag's
# [kernel] config. The package carries vmlinuz, the modules, the device tree
# (/usr/lib/modules/<release>/devicetree) and the A14-11M helpers.
#
# usage: build-a14-11m-kernel-package.sh [--source-repo GIT] --output DIR
#
# --source-repo clones the tag from another copy of SimplyLuma/linux (a local
# clone before the tag is pushed); the default is gitlab.com/simplyluma/linux.
# An x86_64 host cross-compiles (aarch64-linux-gnu-); an aarch64 host builds
# natively. A14_KERNEL_JOBS sets make -j (default 6).
# DIR receives the binary and source RPMs and SHA256SUMS.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
source_repo=https://gitlab.com/simplyluma/linux.git out=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --source-repo) source_repo=${2:?}; shift 2 ;;
    --output) out=${2:?}; shift 2 ;;
    *) sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2 ;;
  esac
done
[ -n "$out" ] || { sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2; }
mkdir -p "$out"
out=$(realpath -e "$out")
jobs=${A14_KERNEL_JOBS:-6}
spec=$repo_root/packaging/rpm/kernel-acer-a14-11m.spec
fail() { printf 'build-a14-11m-kernel-package: %s\n' "$*" >&2; exit 1; }
[ -z "$(git -C "$repo_root" status --porcelain --untracked-files=no)" ] || fail "commit the tree first"
eval "$(python3 - "$repo_root/devices/acer/a14-11m/device.toml" <<'PY'
import shlex, sys, tomllib
k = tomllib.load(open(sys.argv[1], "rb"))["kernel"]
for key in ("tag", "release", "config", "rpm_version_release"):
    print(f"{key}={shlex.quote(k[key])}")
PY
)"
grep -q "^%global kver $release\$" "$spec" || fail "$spec kver is not $release"
[ "$tag" = "luma-kernel-$release" ] || fail "tag $tag is not luma-kernel-$release (the spec's Source1)"
grep -q "^%global luma_kernel_config $config\$" "$spec" || fail "$spec luma_kernel_config is not $config"
top=$out/rpmbuild
[ ! -e "$top" ] || fail "$top exists; use an empty output directory"
mkdir -p "$top"/{SOURCES,SPECS,BUILD,BUILDROOT,RPMS,SRPMS,tmp}

# The tag's tree, exported (no .git, so the release has no -g<commit> suffix).
git clone -q --bare --depth 1 -b "$tag" "$source_repo" "$out/linux.git"
commit=$(git -C "$out/linux.git" rev-parse "$tag^{commit}")
git -C "$out/linux.git" cat-file -e "$tag^{tree}:$config" || fail "$tag has no $config"
git -C "$out/linux.git" archive --format=tar --prefix=linux/ "$tag^{commit}" | gzip -n -6 >"$top/SOURCES/linux-$tag.tar.gz"
rm -rf "$out/linux.git"
printf '{"repository": "https://gitlab.com/simplyluma/linux", "tag": "%s", "commit": "%s", "config": "%s"}\n' \
  "$tag" "$commit" "$config" >"$top/SOURCES/kernel-source.json"
printf 'kernel source: %s = %s\n' "$tag" "$commit"

git -C "$repo_root" archive --format=tar.gz --prefix=luma-acer-a14-11m-sources/ HEAD \
  scripts/devices/acer-a14-11m/system packaging/rpm/kernel-acer-a14-11m.spec \
  LICENSE.md LICENSES >"$top/SOURCES/luma-acer-a14-11m-sources.tar.gz"
cp "$spec" "$top/SPECS/"

defs=(--define "_topdir $top" --define 'dist .fc44')
cross=()
[ "$(uname -m)" = aarch64 ] || cross=(--define '_luma_cross_compile aarch64-linux-gnu-')
export SOURCE_DATE_EPOCH=$(git -C "$repo_root" log -1 --format=%ct)
rpmbuild -bs --target aarch64 "${defs[@]}" \
  "$top/SPECS/kernel-acer-a14-11m.spec" >"$out/source-package.log" 2>&1 || { tail -20 "$out/source-package.log"; exit 1; }
rpmbuild -bb --target aarch64 "${defs[@]}" --define "_tmppath $top/tmp" \
  --define "_smp_mflags -j$jobs" "${cross[@]}" \
  "$top/SPECS/kernel-acer-a14-11m.spec" >"$out/binary-package.log" 2>&1 || { tail -30 "$out/binary-package.log"; exit 1; }
cp -a "$top"/RPMS/aarch64/kernel-acer-a14-11m-"$rpm_version_release".aarch64.rpm \
  "$top"/SRPMS/kernel-acer-a14-11m-"$rpm_version_release".src.rpm "$out/"
rm -rf "$top/BUILD" "$top/BUILDROOT" "$top/tmp"
(cd "$out" && sha256sum ./*.rpm >SHA256SUMS)
printf 'Acer A14-11M kernel package: %s\n' "$out"
