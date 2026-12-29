#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
. "$repo_root/config/desktop/inputs.env"
name=luma-nearby-hand
output="$repo_root/build/packages/$name"
mkdir -p "$output"
work=$(mktemp -d "$output/work.XXXXXX")
mkdir -p "$work"/{SOURCES,SPECS}
tar -C "$repo_root/src" --exclude=__pycache__ -czf "$work/SOURCES/$name.tar.gz" luma-nearby-hand
install -m0644 "$repo_root/LICENSE.md" "$repo_root/src/luma-shell-presentation/nearbyModel.js" \
  "$repo_root/tests/gnome-shell/nearby-who-can-send.js" "$work/SOURCES/"
install -m0644 "$repo_root/packaging/rpm/$name.spec" "$work/SPECS/"
"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$work" "$FEDORA_RPM_BUILD_CONTAINER" '
  set -euo pipefail
  dnf5 -y install rpm-build gettext gjs glib2 python3-pytest python3-cryptography python3-gobject-base dbus-daemon systemd-rpm-macros firewalld-filesystem
  rpmbuild -ba --define "_topdir $PWD" SPECS/luma-nearby-hand.spec
  '
mkdir -p "$output/RPMS/noarch" "$output/SRPMS"
install -m0644 "$work/RPMS/noarch/$LUMA_NEARBY_HAND_NEVRA.rpm" "$output/RPMS/noarch/"
install -m0644 "$work"/SRPMS/*.src.rpm "$output/SRPMS/"
(cd "$output"; sha256sum "RPMS/noarch/$LUMA_NEARBY_HAND_NEVRA.rpm" >SHA256SUMS)
