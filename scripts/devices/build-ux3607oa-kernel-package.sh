#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# devices/asus/ux3607oa/device.toml [kernel] build: kernel-zenbook-a16 from
# config/kernel/zenbook-a16-7.3.json (Linux 7.3.6 and the FixItFoundry A16
# series, hash-checked and replayed to the recorded tree) and
# config/kernel/zenbook-a16.config.
#
# usage: build-ux3607oa-kernel-package.sh --output DIR [--prepared SOURCE BUILD]
#
# UX3607OA_KERNEL_CACHE holds the two archives (default
# /srv/dev-storage/projects/zenbook-a16/inputs); missing ones are downloaded.
# --prepared packages an already configured and built tree (SOURCE from
# prepare-zenbook-a16.sh, BUILD from configure-zenbook-a16.sh + make).
# An x86_64 host cross-compiles (aarch64-linux-gnu-).
set -euo pipefail
repo_root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
[ "${1:-}" = --output ] && [ -n "${2:-}" ] || { sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2; }
mkdir -p "$2"; out=$(realpath -e "$2"); shift 2
prepared=()
if [ "${1:-}" = --prepared ]; then
  prepared=(--define "_luma_prepared_source $(realpath -e "$2")" --define "_luma_prepared_output $(realpath -e "$3")")
fi
cache=${UX3607OA_KERNEL_CACHE:-/srv/dev-storage/projects/zenbook-a16/inputs}
jobs=${UX3607OA_KERNEL_JOBS:-16}
lock=$repo_root/config/kernel/zenbook-a16-7.3.json
spec=$repo_root/packaging/rpm/kernel-zenbook-a16.spec
[ -z "$(git -C "$repo_root" status --porcelain --untracked-files=no)" ] || { echo "commit the tree first" >&2; exit 1; }
top=$out/rpmbuild
[ ! -e "$top" ] || { echo "$top exists; use an empty output directory" >&2; exit 1; }
mkdir -p "$top"/{SOURCES,SPECS,BUILD,BUILDROOT,RPMS,SRPMS,tmp} "$cache"
python3 - "$lock" "$cache" "$top/SOURCES" <<'PY'
import hashlib,json,pathlib,shutil,sys,urllib.request
lock,cache,sources=json.load(open(sys.argv[1])),pathlib.Path(sys.argv[2]),pathlib.Path(sys.argv[3])
for row in lock['sources'].values():
    path=cache/row['name']
    if not path.exists():
        with urllib.request.urlopen(row['url'],timeout=600) as remote: path.write_bytes(remote.read())
    if hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']: sys.exit('hash mismatch: '+row['name'])
    shutil.copyfile(path,sources/row['name'])
PY
git -C "$repo_root" archive --format=tar.gz --prefix=luma-zenbook-a16-sources/ HEAD \
  config/kernel/zenbook-a16-7.3.json config/kernel/zenbook-a16.config \
  scripts/kernel/prepare-zenbook-a16.sh scripts/kernel/configure-zenbook-a16.sh \
  packaging/rpm/kernel-zenbook-a16.spec patches/linux-zenbook-a16 devices/asus/ux3607oa/rtc devices/asus/ux3607oa/usbc LICENSE.md LICENSES >"$top/SOURCES/luma-zenbook-a16-sources.tar.gz"
cp "$spec" "$top/SPECS/"
cross=()
[ "$(uname -m)" = aarch64 ] || cross=(--define '_luma_cross_compile aarch64-linux-gnu-')
export SOURCE_DATE_EPOCH=$(git -C "$repo_root" log -1 --format=%ct)
rpmbuild -bs --target aarch64 --define "_topdir $top" --define 'dist .fc44' \
  "$top/SPECS/kernel-zenbook-a16.spec" >"$out/source-package.log" 2>&1 || { tail -20 "$out/source-package.log"; exit 1; }
rpmbuild -bb --target aarch64 --define "_topdir $top" --define "_tmppath $top/tmp" \
  --define 'dist .fc44' --define "_smp_mflags -j$jobs" "${cross[@]}" "${prepared[@]}" \
  "$top/SPECS/kernel-zenbook-a16.spec" >"$out/binary-package.log" 2>&1 || { tail -30 "$out/binary-package.log"; exit 1; }
cp -a "$top"/RPMS/aarch64/kernel-zenbook-a16-*.aarch64.rpm "$top"/SRPMS/kernel-zenbook-a16-*.src.rpm "$out/"
rm -rf "$top/BUILD" "$top/BUILDROOT" "$top/tmp"
(cd "$out" && sha256sum ./*.rpm >SHA256SUMS)
printf 'A16 kernel package: %s\n' "$out"
