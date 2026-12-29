#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Gather the Luma RPMs the runtime is assembled from into one dnf repository.
#
# The packages are the ones scripts/packages/build-*.sh produce from this
# repository (GTK 4, libadwaita, the developer platform, the Prairie icon
# theme, Luma's fonts, Mesa, pycrdt, SQLite and, on x86_64, the Intel VA-API driver), plus flatpak-runtime-config from
# build-flatpak-runtime-config.sh. Their NEVRAs are checked against
# config/desktop/inputs.env so the runtime can only carry what the operating
# system pins, and the resulting manifest records every file hash.
#
#   collect-luma-rpms.sh [--print-required] [BUILD_PACKAGES_DIR ...]
set -euo pipefail
. "$(dirname -- "$0")/lib.sh"
. "$depot_repo_root/config/desktop/inputs.env"

print_required=0
if [ "${1:-}" = --print-required ]; then print_required=1; shift; fi
packages_dirs=("$@")
[ "${#packages_dirs[@]}" -gt 0 ] || packages_dirs=("$depot_repo_root/build/packages")

# Both desktops use the same source releases. Historical ARM preview aliases
# belong to their original device builds and must not downgrade this runtime.
case "$DEPOT_ARCH" in
  x86_64|aarch64) ;;
  *) depot_die "unsupported runtime architecture: $DEPOT_ARCH" ;;
esac
gtk=${GTK4_NEVRA%.*}.$DEPOT_ARCH
adwaita=${LIBADWAITA_NEVRA%.*}.$DEPOT_ARCH
platform=${LUMA_DEVELOPER_PLATFORM_X86_64_NEVRA%.*}.$DEPOT_ARCH
# flatpak-runtime-config is built from this repository's spec
# (build-flatpak-runtime-config.sh): require the version and release it makes.
runtime_config_spec=$depot_repo_root/packaging/flatpak/runtime/flatpak-runtime-config/flatpak-runtime-config.spec
runtime_config_version=$(sed -n 's/^Version:[[:space:]]*\([^[:space:]]*\).*/\1/p' "$runtime_config_spec")
runtime_config_release=$(sed -n 's/^Release:[[:space:]]*\([^%[:space:]]*\).*/\1/p' "$runtime_config_spec")
[ -n "$runtime_config_version" ] && [ -n "$runtime_config_release" ] ||
  depot_die "no Version or Release in $runtime_config_spec"
runtime_config=flatpak-runtime-config-$runtime_config_version-$runtime_config_release.fc$DEPOT_FEDORA_RELEASE.$DEPOT_ARCH
required=("$gtk" "${gtk/gtk4-/gtk4-devel-}" "${gtk/gtk4-/gtk4-devel-tools-}"
  "$adwaita" "${adwaita/libadwaita-/libadwaita-devel-}"
  "$platform" "${platform/luma-developer-platform-/luma-developer-platform-devel-}"
  "$LUMA_DEVELOPER_PLATFORM_SDK_NEVRA" "$FIGTREE_NEVRA" "$CAVEAT_NEVRA"
  "$PRAIRIE_ICON_THEME_NEVRA" "$runtime_config")
# Luma's Mesa (H.264/H.265 hardware encode) for every runtime component: the
# luma repository shadows Fedora's, so the whole family the Platform, GL.default
# and the SDK install must be present at the one release.
mesa=${MESA_NEVRA%.*}.$DEPOT_ARCH
for subpackage in dri-drivers filesystem libEGL libEGL-devel libGL libGL-devel libgbm libgbm-devel vulkan-drivers; do
  required+=("${mesa/mesa-dri-drivers-/mesa-$subpackage-}")
done
# pycrdt (Yjs CRDT bindings) for the Platform: Fedora 44 does not ship it.
case "$DEPOT_ARCH" in
  x86_64) required+=("$PYTHON_PYCRDT_NEVRA") ;;
  aarch64) required+=("$PYTHON_PYCRDT_AARCH64_NEVRA") ;;
esac
# SQLite that syncs the folder of its journal (patches/sqlite): the Platform's
# library, and the SDK's program and headers at the same release.
sqlite=${SQLITE_NEVRA%.*}.$DEPOT_ARCH
required+=("$sqlite" "${sqlite/sqlite-/sqlite-libs-}" "${sqlite/sqlite-/sqlite-devel-}")
# The x86_64 GL extension carries Luma's Intel VA-API driver (iHD).
[ "$DEPOT_ARCH" != x86_64 ] || required+=("$INTEL_MEDIA_DRIVER_NEVRA")

# The owner-patched WebKit pairs are runtime inputs, including their matching
# SDK headers. Supplying just a package directory cannot silently omit them.
if [ -n "${WEBKITGTK6_NEVRA:-}${JAVASCRIPTCOREGTK6_NEVRA:-}${WEBKIT2GTK41_NEVRA:-}${JAVASCRIPTCOREGTK41_NEVRA:-}" ]; then
  : "${WEBKITGTK6_NEVRA:?the coherent owner WebKit6 pin is required}"
  : "${JAVASCRIPTCOREGTK6_NEVRA:?the coherent owner JavaScriptCore6 pin is required}"
  : "${WEBKIT2GTK41_NEVRA:?the coherent owner WebKit4.1 pin is required}"
  : "${JAVASCRIPTCOREGTK41_NEVRA:?the coherent owner JavaScriptCore4.1 pin is required}"
  for key in WEBKITGTK6_NEVRA JAVASCRIPTCOREGTK6_NEVRA WEBKIT2GTK41_NEVRA JAVASCRIPTCOREGTK41_NEVRA; do
    owner_identity=${!key}
    [[ "$owner_identity" == *.x86_64 || "$owner_identity" == *.aarch64 ]] ||
      depot_die "invalid architecture in owner WebKit pin $key"
    printf -v "$key" '%s.%s' "${owner_identity%.*}" "$DEPOT_ARCH"
  done
  required+=("$WEBKITGTK6_NEVRA" "${WEBKITGTK6_NEVRA/webkitgtk6.0-/webkitgtk6.0-devel-}"
    "$JAVASCRIPTCOREGTK6_NEVRA" "${JAVASCRIPTCOREGTK6_NEVRA/javascriptcoregtk6.0-/javascriptcoregtk6.0-devel-}"
    "$WEBKIT2GTK41_NEVRA" "${WEBKIT2GTK41_NEVRA/webkit2gtk4.1-/webkit2gtk4.1-devel-}"
    "$JAVASCRIPTCOREGTK41_NEVRA" "${JAVASCRIPTCOREGTK41_NEVRA/javascriptcoregtk4.1-/javascriptcoregtk4.1-devel-}")
fi

# Resolve without touching output state, so CI and callers can preflight the
# complete tuple before invoking the assembler or requesting a signing job.
if [ "$print_required" = 1 ]; then printf '%s\n' "${required[@]}"; exit 0; fi
for directory in "${packages_dirs[@]}"; do
  [ -d "$directory" ] || depot_die "no package build output at $directory"
done

install -d -m 0755 "$(dirname "$depot_rpms")" "$DEPOT_ROOT/locks"
exec 9>"$DEPOT_ROOT/locks/runtime-rpms-$DEPOT_ARCH.lock"
flock -w 120 9 || depot_die "another runtime repository operation is active"
staging=$(mktemp -d "${depot_rpms}.partial.XXXXXX")
trap 'rm -rf "$staging"' EXIT
for identity in "${required[@]}"; do
  mapfile -d '' matches < <(find "${packages_dirs[@]}" -type f -name "$identity.rpm" -print0)
  [ "${#matches[@]}" -gt 0 ] || depot_die "missing exact runtime RPM $identity in the supplied package output directories"
  expected_sha=
  for match in "${matches[@]}"; do
    actual=$(rpm -qp --nosignature --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}' "$match") || depot_die "invalid RPM: $match"
    [ "$actual" = "$identity" ] || depot_die "RPM filename/header mismatch: $match carries $actual"
    sha=$(sha256sum "$match" | cut -d' ' -f1)
    [ -z "$expected_sha" ] || [ "$sha" = "$expected_sha" ] || depot_die "conflicting bytes for $identity"
    expected_sha=$sha
  done
  install -m 0644 "${matches[0]}" "$staging/$identity.rpm"
  depot_log "collected exact $identity ($expected_sha)"
done
depot_in_tools createrepo_c --quiet "$staging"
(cd "$staging" && sha256sum ./*.rpm) >"$staging/SHA256SUMS"
# A missing or rejected input leaves the previous coherent runtime repository
# available. Once complete, retain it for recovery rather than deleting it.
if [ -e "$depot_rpms" ]; then
  previous="${depot_rpms}.previous.$(date -u +%Y%m%dT%H%M%S)-$$"
  mv "$depot_rpms" "$previous"
fi
mv "$staging" "$depot_rpms"
depot_log "repository ready: $depot_rpms"
