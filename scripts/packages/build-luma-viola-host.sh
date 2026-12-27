#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The image's part of Viola. No engine: the browser is its signed Flatpak.
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
. "$repo_root/config/desktop/inputs.env"
name=luma-viola-host
output="$repo_root/build/packages/$name"
viola="$repo_root/src/external/viola/chromium-linux"
mkdir -p "$output"
work=$(mktemp -d "$output/work.XXXXXX")
mkdir -p "$work"/{SOURCES,SPECS} "$work/tree/$name"/{service,service-all,icons,package}
tree="$work/tree/$name"
cp -R "$repo_root/src/luma-viola-host" "$tree/host"
# The display service and the identity have one source, the one the Flatpak is built from.
install -m0644 "$viola"/appkit-spike/{viola_host,display_leases,engine_display}.py "$tree/service/"
install -m0644 "$viola"/appkit-spike/*.py "$tree/service-all/"
install -m0644 "$viola"/appkit-spike/assets/viola-icon/viola-{16,24,32,48,64,128,256,512,1024}.png "$tree/icons/"
install -m0644 "$viola/appkit-spike/assets/org.projectluma.Viola.NativeIntegration.svg" "$tree/icons/viola.svg"
install -m0644 "$viola"/luma-package/{viola-browser,com.rhyme.viola}.desktop \
  "$viola"/luma-package/luma-viola-{user,dbus-socket}.conf "$tree/package/"
install -m0644 "$repo_root/LICENSE.md" "$tree/LICENSE.md"
install -m0644 "$repo_root/LICENSES/GPL-3.0-or-later.txt" "$tree/COPYING.GPL-3.0"
find "$tree" -type d -name __pycache__ -prune -exec rm -rf {} +
tar -C "$work/tree" --sort=name --owner=0 --group=0 --numeric-owner -czf "$work/SOURCES/$name.tar.gz" "$name"
install -m0644 "$repo_root/packaging/rpm/$name.spec" "$work/SPECS/"
"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$work" "$FEDORA_RPM_BUILD_CONTAINER" '
  set -euo pipefail
  dnf5 -y install rpm-build desktop-file-utils python3 systemd-rpm-macros
  rpmbuild -ba --define "_topdir $PWD" SPECS/luma-viola-host.spec
  '
mkdir -p "$output/RPMS/noarch" "$output/SRPMS"
install -m0644 "$work/RPMS/noarch/$LUMA_VIOLA_HOST_NEVRA.rpm" "$output/RPMS/noarch/"
install -m0644 "$work"/SRPMS/*.src.rpm "$output/SRPMS/"
(cd "$output"; sha256sum "RPMS/noarch/$LUMA_VIOLA_HOST_NEVRA.rpm" >SHA256SUMS)
