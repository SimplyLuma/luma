#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build one Python package spec from its PyPI sdist in the Fedora 44 builder.
# The recipes scripts/packages/build-python-<name>.sh call it.
#
#   pypi-rpm.sh SPEC_NAME EXPECTED_NEVRA SDIST_URL SDIST_SHA256 [DEPENDENCY_RPM...]
#
# The sdist is fetched once into build/cache/sources and checked against its
# pinned SHA-256; its file name must carry the spec's Version. DEPENDENCY_RPMs
# (Luma builds of BuildRequires Fedora lacks) are installed before the spec's
# BuildRequires. The binary RPM must match EXPECTED_NEVRA (the inputs.env pin).
# RPMs land in build/packages/SPEC_NAME/RPMS/<arch>, source RPMs in SRPMS.
set -euo pipefail
if [ "$#" -lt 4 ]; then
  printf 'usage: %s SPEC_NAME EXPECTED_NEVRA SDIST_URL SDIST_SHA256 [DEPENDENCY_RPM...]\n' "$0" >&2
  exit 2
fi
name=$1 expected_nevra=$2 sdist_url=$3 sdist_sha256=$4
shift 4
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
[ "$(uname -s)" = Linux ] || { printf 'error: build %s on a Fedora Linux builder\n' "$name" >&2; exit 1; }
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture

spec="$repo_root/packaging/rpm/$name.spec"
version=$(awk '/^Version:/ {print $2; exit}' "$spec")
sdist=$(basename "$sdist_url")
case "$sdist" in
  *-"$version".tar.gz) ;;
  *) printf 'error: %s is at %s; pin the sdist of that version\n' "$name" "$version" >&2; exit 1 ;;
esac
cache="$repo_root/build/cache/sources"
mkdir -p "$cache"
if ! printf '%s  %s\n' "$sdist_sha256" "$cache/$sdist" | sha256sum --check --status 2>/dev/null; then
  curl -fsSL --retry 3 -o "$cache/$sdist.partial" "$sdist_url"
  printf '%s  %s\n' "$sdist_sha256" "$cache/$sdist.partial" | sha256sum --check --status || {
    printf 'error: %s does not match its pinned SHA-256\n' "$sdist" >&2; exit 1;
  }
  mv "$cache/$sdist.partial" "$cache/$sdist"
fi

output_dir="$repo_root/build/packages/$name"
mkdir -p "$output_dir"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS,deps}
install -m 0644 "$cache/$sdist" "$rpmbuild_dir/SOURCES/"
install -m 0644 "$spec" "$rpmbuild_dir/SPECS/"
for dependency in "$@"; do
  test -f "$dependency" || { printf 'error: missing dependency RPM %s\n' "$dependency" >&2; exit 1; }
  install -m 0644 "$dependency" "$rpmbuild_dir/deps/"
done

"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$rpmbuild_dir" "$builder_container" "
  set -euo pipefail
  dnf5 -q -y install rpm-build dnf5-plugins pyproject-rpm-macros
  if ls deps/*.rpm >/dev/null 2>&1; then dnf5 -q -y install ./deps/*.rpm; fi
  dnf5 -q -y builddep SPECS/$name.spec
  rpmbuild -ba --define \"_topdir \$PWD\" SPECS/$name.spec
"

rpm_arch=${expected_nevra##*.}
rpm="$rpmbuild_dir/RPMS/$rpm_arch/$expected_nevra.rpm"
test -f "$rpm" || { printf 'error: %s.rpm was not built (pin and spec differ?)\n' "$expected_nevra" >&2; exit 1; }
test "$(rpm -qp --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}' "$rpm")" = "$expected_nevra" || {
  printf 'error: %s RPM header differs from its pin\n' "$name" >&2; exit 1;
}
rm -rf "$output_dir/RPMS" "$output_dir/SRPMS"
install -d "$output_dir/RPMS/$rpm_arch" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir/RPMS/$rpm_arch"/*.rpm "$output_dir/RPMS/$rpm_arch/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.src.rpm "$output_dir/SRPMS/"
(cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS)
printf '%s packages: %s\n' "$name" "$output_dir"
