#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Build the luma-cast-googlecast RPM: the Google Cast backend and its sender,
# compiled against Open Screen's libcast at a pinned revision with Fedora's
# toolchain (src/luma-cast/backends/googlecast/sender/build-sender.sh).
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"

openscreen_commit=a904f5b8a37bc4c2aa8615e038cab03cc3adc0cf

[ "$(uname -s)" = Linux ] || { printf 'error: build luma-cast-googlecast on a Fedora Linux builder\n' >&2; exit 1; }
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture

output_dir="$repo_root/build/packages/luma-cast-googlecast"
mkdir -p "$(dirname "$output_dir")"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}

# Source0: the backend, its data, license and tests.
backend_dir="$work_dir/src/luma-cast-googlecast"
mkdir -p "$backend_dir/tests" "$backend_dir/tests-support"
cp "$repo_root/src/luma-cast/backends/googlecast/luma_cast_googlecast.py" "$backend_dir/"
cp -R "$repo_root/src/luma-cast/backends/googlecast/data" "$repo_root/src/luma-cast/LICENSES" "$backend_dir/"
cp "$repo_root/tests/luma-cast/test_googlecast.py" "$backend_dir/tests/"
cp -R "$repo_root/tests/luma-cast/fixtures" "$backend_dir/tests/"
cp "$repo_root/src/luma-cast/data/dbus/org.projectluma.Cast1.Backend.xml" "$backend_dir/tests-support/"
cp -R "$repo_root/src/luma-cast/backends/googlecast/sender" "$work_dir/sender-src"
source_date_epoch=${SOURCE_DATE_EPOCH:-$(git -C "$repo_root" log -1 --format=%ct HEAD)}
tar -C "$work_dir/src" --sort=name --mtime="@$source_date_epoch" --owner=0 --group=0 \
  --numeric-owner -cf - luma-cast-googlecast | gzip -n >"$rpmbuild_dir/SOURCES/luma-cast-googlecast.tar.gz"
install -m 0644 "$repo_root/packaging/rpm/luma-cast-googlecast.spec" "$rpmbuild_dir/SPECS/"
cp -R "$work_dir/sender-src" "$rpmbuild_dir/sender-src"
# BuildRequires luma-cast-backend-common (%check imports it): the given RPM, the pinned one
# staged under build/packages/luma-cast-dlna, or one built from this tree.
common_rpm=${LUMA_CAST_BACKEND_COMMON_RPM:-$repo_root/build/packages/luma-cast-dlna/RPMS/noarch/$LUMA_CAST_BACKEND_COMMON_NEVRA.rpm}
if [ ! -f "$common_rpm" ]; then
  bash "$repo_root/scripts/packages/build-luma-cast-dlna.sh"
  common_rpm=$(ls "$repo_root"/build/packages/luma-cast-dlna/RPMS/noarch/luma-cast-backend-common-*.rpm)
fi
mkdir -p "$rpmbuild_dir/deps" && cp "$common_rpm" "$rpmbuild_dir/deps/"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$rpmbuild_dir" "$builder_container" "
    set -euo pipefail
    dnf5 -q -y install --allowerasing git python3 python3-devel python3-gobject python3-zeroconf \
      clang lld llvm compiler-rt ninja-build glib2-devel pkgconf-pkg-config rpm-build systemd-rpm-macros which
    dnf5 -q -y install ./deps/*.rpm
    top=\$PWD
    ws=\$(mktemp -d /tmp/openscreen.XXXXXX) stage=\$(mktemp -d /tmp/sender.XXXXXX)
    bash sender-src/build-sender.sh $openscreen_commit \"\$top/sender-src\" \"\$ws\" \"\$stage\"
    tar -C \"\$stage\" --sort=name --mtime=@$source_date_epoch --owner=0 --group=0 --numeric-owner -cf - sender \\
      | gzip -n > \"\$top/SOURCES/luma-cast-googlecast-sender.tar.gz\"
    cd \"\$top\"
    rpmbuild -ba --define \"_topdir \$PWD\" SPECS/luma-cast-googlecast.spec
    rm -rf \"\$ws\" \"\$stage\"
  "

rm -rf "$output_dir"
install -d -m 0755 "$output_dir/RPMS/$architecture" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir"/RPMS/"$architecture"/*.rpm "$output_dir/RPMS/$architecture/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.rpm "$output_dir/SRPMS/"
(cd "$output_dir" && sha256sum RPMS/*/*.rpm SRPMS/*.rpm >SHA256SUMS)
printf 'luma-cast-googlecast RPMs: %s\n' "$output_dir/RPMS/$architecture"
