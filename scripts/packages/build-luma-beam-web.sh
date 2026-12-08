#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# luma-beam-web (noarch): Beam's browser receiver. %check runs the unit tests, the
# browser crypto under Node and an in-process join up to a webrtcbin offer.

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"

for tool in mktemp podman sha256sum tar; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf 'error: required build tool is missing: %s\n' "$tool" >&2
    exit 1
  }
done

case "$(uname -m)" in
  x86_64) container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported build architecture\n' >&2; exit 1 ;;
esac

output_dir="$repo_root/build/packages/luma-beam-web"
mkdir -p "$(dirname -- "$output_dir")"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT
rpmbuild_dir="$work_dir/rpmbuild"
source_dir="$work_dir/luma-beam-web"
chmod 0755 "$work_dir"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS} "$source_dir"
cp -R "$repo_root/src/luma-beam-web/luma_beam_web" "$repo_root/src/luma-beam-web/bin" \
  "$repo_root/src/luma-beam-web/web" "$repo_root/src/luma-beam-web/LICENSES" "$source_dir/"
mkdir -p "$source_dir/tests"
cp "$repo_root"/src/luma-beam-web/tests/*.py "$repo_root"/src/luma-beam-web/tests/*.mjs "$source_dir/tests/"
cp "$repo_root/src/luma-beam-web/README.md" "$source_dir/"
tar -C "$work_dir" -czf "$rpmbuild_dir/SOURCES/luma-beam-web.tar.gz" luma-beam-web
install -m 0644 "$repo_root/packaging/rpm/luma-beam-web.spec" "$rpmbuild_dir/SPECS/"
chmod -R a+rX "$rpmbuild_dir"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$rpmbuild_dir" "$container" '
    set -euo pipefail
    dnf5 -y install rpm-build python3-devel python3-gobject nodejs gstreamer1 gstreamer1-plugins-base \
      gstreamer1-plugins-good gstreamer1-plugins-bad-free libnice-gstreamer1 libsoup3
    rpmbuild -ba --define "_topdir $PWD" SPECS/luma-beam-web.spec
    rpm_path=$(find RPMS/noarch -name "luma-beam-web-[0-9]*.rpm" -print -quit)
    test -n "$rpm_path"
    verify=$(mktemp -d)
    cd "$verify"
    set +o pipefail
    { rpm2cpio "$OLDPWD/$rpm_path" || [ $? -eq 141 ]; } | cpio -idm --quiet
    set -o pipefail
    test -x usr/bin/luma-beam-web
    test -f usr/share/luma-beam-web/web/index.html
    test -f usr/share/luma-beam-web/web/beam-crypto.mjs
  '

rm -rf "$output_dir"
install -d -m 0755 "$output_dir/RPMS/noarch" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir"/RPMS/noarch/*.rpm "$output_dir/RPMS/noarch/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.rpm "$output_dir/SRPMS/"
(
  cd "$output_dir"
  find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS
)

printf 'Beam browser receiver package: %s\n' "$output_dir"
