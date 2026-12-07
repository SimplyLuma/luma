#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Build luma-qcom-laptop-audio (noarch) from the audioreach-topology archive the
# spec pins by commit and SHA-256 and the files in packaging/qcom-laptop-audio.

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
spec="$repo_root/packaging/rpm/luma-qcom-laptop-audio.spec"
global() { sed -n "s/^%global $1 //p" "$spec"; }

case $(uname -m) in
  aarch64) container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) container=$FEDORA_RPM_BUILD_CONTAINER ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$(uname -m)

output_dir="$repo_root/build/packages/luma-qcom-laptop-audio"
mkdir -p "$(dirname "$output_dir")"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}

commit=$(global audioreach_commit)
sha256=$(global audioreach_sha256)
archive="$rpmbuild_dir/SOURCES/audioreach-topology-$commit.tar.gz"
curl -fsSL --retry 3 -o "$archive" \
  "https://github.com/linux-msm/audioreach-topology/archive/$commit/audioreach-topology-$commit.tar.gz"
echo "$sha256  $archive" | sha256sum -c --quiet - || {
  printf 'error: audioreach-topology %s differs from the recorded archive\n' "$commit" >&2; exit 1; }
tar -C "$repo_root/packaging" --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 \
  -czf "$rpmbuild_dir/SOURCES/luma-qcom-laptop-audio.tar.gz" qcom-laptop-audio
install -m 0644 "$spec" "$rpmbuild_dir/SPECS/"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$rpmbuild_dir" "$container" "
    set -euo pipefail
    dnf5 -q -y install --allowerasing rpm-build dnf5-plugins
    dnf5 -q -y builddep --allowerasing SPECS/luma-qcom-laptop-audio.spec
    rpmbuild -ba --define \"_topdir \$PWD\" --define 'dist .fc44' SPECS/luma-qcom-laptop-audio.spec
  "

rm -rf "$output_dir"
install -d -m 0755 "$output_dir/RPMS/noarch" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir"/RPMS/noarch/*.rpm "$output_dir/RPMS/noarch/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.rpm "$output_dir/SRPMS/"
(cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS)
printf 'Snapdragon laptop audio package: %s\n' "$output_dir"
