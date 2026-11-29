#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build native Connect using its existing deterministic source/spec boundary.
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
. "$repo_root/config/desktop/inputs.env"
for tool in python3 rpm podman sha256sum; do command -v "$tool" >/dev/null; done
output="$repo_root/build/packages/luma-continuity"
mkdir -p "$output"
version=$(awk '/^Version:/ {print $2;exit}' "$repo_root/packaging/rpm/luma-continuity.spec")
release=$(awk '/^Release:/ {sub(/%\{\?dist\}/,"",$2);print $2;exit}' "$repo_root/packaging/rpm/luma-continuity.spec")
for old in "$output"/RPMS/noarch/"luma-continuity-$version-$release"*.rpm; do
  [ ! -e "$old" ] || { printf 'error: successful immutable release already exists: %s\n' "$old" >&2;exit 1; }
done
work=$(mktemp -d "$output/work.XXXXXX")
mkdir -p "$work"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS,dependencies}
python3 "$repo_root/scripts/packages/build-luma-continuity-source.py" "$work/SOURCES/luma-continuity.tar.gz"
install -m 0644 "$repo_root/packaging/rpm/luma-continuity.spec" "$work/SPECS/"
install -m 0644 "$repo_root/src/luma-shell-state/org.project_luma.shell-state.gschema.xml" "$work/SOURCES/"
# A prior qualified shared app release supplies native protocol providers for
# the Connect tests. This never builds a second implementation or installs live.
prairie=${LUMA_CONTINUITY_PRAIRIE_RPM:-}
[ -f "$prairie" ] || { printf 'error: LUMA_CONTINUITY_PRAIRIE_RPM must name a qualified shared-app RPM\n' >&2;exit 1; }
[ "$(rpm -qp --qf '%{NAME}' "$prairie")" = prairie-core-apps ] || exit 1
install -m 0644 "$prairie" "$work/dependencies/"
# Installing the protocol provider also requires its non-Fedora background
# service. Carry the exact pin instead of relying on a pre-populated builder.
background_nevra=$(awk '$1 ~ /^luma-background-/ {print $1;exit}' "$repo_root/config/desktop/packages.txt")
[ -n "$background_nevra" ] || { printf 'error: no pinned background service\n' >&2;exit 1; }
background=${LUMA_BACKGROUND_RPM:-$repo_root/build/packages/luma-background/RPMS/noarch/$background_nevra.rpm}
[ -f "$background" ] || { printf 'error: build the pinned background service first: %s\n' "$background" >&2;exit 1; }
[ "$(rpm -qp --qf '%{NVRA}' "$background")" = "$background_nevra" ] || exit 1
install -m 0644 "$background" "$work/dependencies/"
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
[ "$architecture" = "$(uname -m)" ] || { printf 'error: Connect requires a native builder\n' >&2;exit 1; }
case "$architecture" in
  x86_64) platform_nevra=$LUMA_DEVELOPER_PLATFORM_X86_64_NEVRA;builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) platform_nevra=$LUMA_DEVELOPER_PLATFORM_AARCH64_NEVRA;builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported Connect architecture: %s\n' "$architecture" >&2;exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture
platform="$repo_root/build/packages/luma-developer-platform/$architecture/RPMS/$platform_nevra.rpm"
[ -f "$platform" ] || { printf 'error: build the exact pinned Luma platform first: %s\n' "$platform" >&2;exit 1; }
[ "$(rpm -qp --qf '%{NVRA}' "$platform")" = "$platform_nevra" ] || exit 1
install -m 0644 "$platform" "$work/dependencies/"
# prairie-core-apps requires Luma's installer, the installer's two non-Fedora runtime
# dependencies and the Prairie icon theme: admit their complete local closure.
case "$architecture" in
  x86_64) apk_nevra=$LUMA_APK_METADATA_X86_64_NEVRA;portal_nevra=$XDG_DESKTOP_PORTAL_NEVRA ;;
  aarch64) apk_nevra=$LUMA_APK_METADATA_AARCH64_NEVRA;portal_nevra=$XDG_DESKTOP_PORTAL_AARCH64_NEVRA ;;
esac
# The installer requires Luma's xdg-desktop-portal build; stage the pinned one.
portal="$repo_root/build/packages/xdg-desktop-portal/$architecture/RPMS/$portal_nevra.rpm"
[ -f "$portal" ] || { printf 'error: build the pinned xdg-desktop-portal first: %s\n' "$portal" >&2;exit 1; }
install -m 0644 "$portal" "$work/dependencies/"
for prerequisite in \
  "luma-application-installer/RPMS/noarch/$LUMA_APPLICATION_INSTALLER_NEVRA.rpm" \
  "luma-apk-metadata/RPMS/$architecture/$apk_nevra.rpm" \
  "luma-appimage-compat/RPMS/$architecture/luma-appimage-compat-0.1.0-1.luma.1.fc44.$architecture.rpm" \
  "prairie-icon-theme/RPMS/noarch/$PRAIRIE_ICON_THEME_NEVRA.rpm"; do
  path="$repo_root/build/packages/$prerequisite"
  [ -f "$path" ] || { printf 'error: missing Connect build prerequisite: %s\n' "$path" >&2;exit 1; }
  install -m 0644 "$path" "$work/dependencies/"
done
# Luma-built Python modules Fedora does not ship (Connect's account client), each
# from its own spec first, as build-prairie-core-apps.sh stages them.
for dependency in python-authlib:python3-authlib python-joserfc:python3-joserfc; do
  package_dir=${dependency%%:*}
  rpm_name=${dependency##*:}
  found=$(find "$repo_root/build/packages/$package_dir" -path '*/RPMS/noarch/*' \
    -name "$rpm_name-[0-9]*.noarch.rpm" -print 2>/dev/null | sort | tail -n 1)
  [ -n "$found" ] || { printf 'error: build %s first; no %s RPM under build/packages/%s\n' \
    "$package_dir" "$rpm_name" "$package_dir" >&2;exit 1; }
  install -m 0644 "$found" "$work/dependencies/"
done
figtree="$repo_root/build/packages/figtree-fonts/RPMS/noarch/$FIGTREE_NEVRA.rpm"
[ -f "$figtree" ] || { printf 'error: build the exact pinned Figtree font first: %s\n' "$figtree" >&2;exit 1; }
install -m 0644 "$figtree" "$work/dependencies/"
export LUMA_RPM_BUILDER_NAME=${LUMA_RPM_BUILDER_NAME:-luma-continuity-rpm-builder-f44}
"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$work" "$builder_container" '
  set -euo pipefail
  # The Luma packages are the exact local pins; their Fedora requirements come
  # from the pinned builder release (a clean builder has no package cache).
  # Missing build requirements fail normally in rpmbuild; never ignore them.
  dnf5 -q -y --setopt=install_weak_deps=False install rpm-build dependencies/*.rpm
  # Everything else the spec declares, so this list cannot fall behind it.
  rpmspec -q --buildrequires SPECS/luma-continuity.spec | xargs -r -d "\n" dnf5 -q -y install
  rpmbuild -ba --define "_topdir $PWD" SPECS/luma-continuity.spec
'
for kind in RPMS/noarch SRPMS; do
  mkdir -p "$output/$kind"
  files=("$work/$kind"/"luma-continuity-$version-$release"*.rpm)
  [ "${#files[@]}" -eq 1 ] && [ -f "${files[0]}" ] || exit 1
  install -m 0644 "${files[0]}" "$output/$kind/"
done
(cd "$output" && sha256sum RPMS/noarch/*.rpm SRPMS/*.rpm >SHA256SUMS)
printf 'Connect packages: %s\n' "$output"
