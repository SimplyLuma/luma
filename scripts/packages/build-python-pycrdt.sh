#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build python3-pycrdt (Yjs CRDT bindings, for the Platform runtime) from the
# PyPI sdist and its vendored, locked crates.
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
. "$repo_root/config/desktop/inputs.env"
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER; expected_nevra=$PYTHON_PYCRDT_NEVRA ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64; expected_nevra=$PYTHON_PYCRDT_AARCH64_NEVRA ;;
  *) printf 'error: unsupported pycrdt architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture
output_dir="$repo_root/build/packages/python-pycrdt"
mkdir -p "$output_dir"
work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
mkdir -p "$rpmbuild_dir/source-repo/scripts/packages" "$rpmbuild_dir/source-repo/packaging/rpm"
install -m 0755 "$repo_root/scripts/packages/build-python-pycrdt-source.sh" \
  "$rpmbuild_dir/source-repo/scripts/packages/"
install -m 0644 "$repo_root/packaging/rpm/python-pycrdt.spec" "$rpmbuild_dir/source-repo/packaging/rpm/"
install -m 0644 "$repo_root/packaging/rpm/python-pycrdt.spec" "$rpmbuild_dir/SPECS/"
install -m 0644 "$repo_root/patches/python-pycrdt/"*.patch "$rpmbuild_dir/SOURCES/"
"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$rpmbuild_dir" "$builder_container" '
  set -euo pipefail
  dnf5 -q -y install cargo rust gcc curl rpm-build cargo-rpm-macros pyproject-rpm-macros \
    python3-devel maturin python3-anyio python3-pytest python3-trio python3-pydantic
  source-repo/scripts/packages/build-python-pycrdt-source.sh "$PWD/SOURCES"
  rpmbuild -ba --define "_topdir $PWD" SPECS/python-pycrdt.spec
'
rpm="$rpmbuild_dir/RPMS/$architecture/$expected_nevra.rpm"
srpm="$rpmbuild_dir/SRPMS/python-pycrdt-$PYTHON_PYCRDT_VERSION-$PYTHON_PYCRDT_RELEASE.fc44.src.rpm"
test -f "$rpm" && test -f "$srpm" || { printf 'error: expected pycrdt artifacts are missing\n' >&2; exit 1; }
test "$(rpm -qp --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}' "$rpm")" = "$expected_nevra" || {
  printf 'error: pycrdt RPM header differs from its admitted pin\n' >&2; exit 1;
}
install -d "$output_dir/RPMS/$architecture" "$output_dir/SRPMS"
for artifact in "$rpmbuild_dir/RPMS/$architecture"/*.rpm "$srpm"; do
  case "$artifact" in
    *.src.rpm) destination="$output_dir/SRPMS/$(basename "$artifact")" ;;
    *) destination="$output_dir/RPMS/$architecture/$(basename "$artifact")" ;;
  esac
  if test -e "$destination"; then
    cmp -s "$artifact" "$destination" || { printf 'error: refusing to replace existing artifact identity\n' >&2; exit 1; }
  else
    install -m 0644 "$artifact" "$destination"
  fi
done
(cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS)
printf 'pycrdt packages: %s\n' "$output_dir"
