#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Hyprland, its libraries and companions (lock screen, idle daemon, wallpaper,
# portal, polkit agent, launcher), rebuilt by Luma from the source RPMs pinned
# in config/desktop/hyprland-sources.txt, in that order, in one build
# container: each package builds against the ones before it, never against a
# COPR or Fedora binary of the same name. Patches in patches/<name>/ are added
# to that package (hyprlock: logind LockedHint). Not image packages: the
# Hyprland desktop Mod (config/mods/hyprland) takes them through its
# repository-only pins (config/desktop/repository-packages.txt).
#
# Output: build/packages/hyprland/<arch>/{RPMS,SRPMS,SHA256SUMS}.

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
group=hyprland
sources="$repo_root/config/desktop/hyprland-sources.txt"
luma_release=luma.1
changelog_date='Sun Dec 06 2026'

for tool in cpio curl mktemp podman rpm2cpio sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf 'error: required %s build tool is missing: %s\n' "$group" "$tool" >&2
    exit 1
  }
done
[ "$(uname -s)" = Linux ] || {
  printf 'error: build %s on a Fedora Linux builder\n' "$group" >&2
  exit 1
}

architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported %s architecture: %s\n' "$group" "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture
# The build installs each package's -devel into its container: never into a
# cached builder that other packages share.
export LUMA_RPM_BUILDER_MODE=${LUMA_RPM_BUILDER_MODE:-build}

cache_dir="$repo_root/build/cache/srpm"
output_dir="$repo_root/build/packages/$group/$architecture"
mkdir -p "$cache_dir" "$output_dir"
work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
: >"$work_dir/order.txt"

names=()
while read -r name sha256 url; do
  case $name in ''|'#'*) continue ;; esac
  names+=("$name")
  srpm="$cache_dir/${url##*/}"
  [ -f "$srpm" ] || curl -fL --retry 3 -o "$srpm" "$url"
  printf '%s  %s\n' "$sha256" "$srpm" | sha256sum --check --status || {
    printf 'error: %s source RPM checksum mismatch\n' "$name" >&2
    exit 1
  }
  top="$work_dir/pkgs/$name"
  mkdir -p "$top"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS} "$work_dir/x/$name"
  # Not a pipe: cpio stops reading at the archive trailer, and under pipefail
  # rpm2cpio's padding write after it can die of SIGPIPE (exit 141).
  rpm2cpio "$srpm" >"$work_dir/payload.cpio"
  ( cd "$work_dir/x/$name" && cpio -idm --quiet <"$work_dir/payload.cpio" )
  rm -f "$work_dir/payload.cpio"
  spec="$top/SPECS/$name.spec"
  mv "$work_dir/x/$name/$name.spec" "$spec"
  find "$work_dir/x/$name" -maxdepth 1 -type f -exec mv -t "$top/SOURCES" {} +
  # Luma's release: the packager's %autorelease base number, then luma.N. No
  # rpmautospec (no git history in a source RPM): the changelog names this build.
  [ "$(grep -cE '^Release:[[:space:]]+%autorelease( -b[0-9]+)?[[:space:]]*$' "$spec")" = 1 ] || {
    printf 'error: %s: expected one "Release: %%autorelease [-bN]" line\n' "$name" >&2
    exit 1
  }
  sed -i -E \
    -e 's/^(Release:[[:space:]]+)%autorelease -b([0-9]+)[[:space:]]*$/\1\2.'"$luma_release"'%{?dist}/' \
    -e 's/^(Release:[[:space:]]+)%autorelease[[:space:]]*$/\11.'"$luma_release"'%{?dist}/' "$spec"
  grep -qx '%autochangelog' "$spec" || { printf 'error: %s: no %%autochangelog\n' "$name" >&2; exit 1; }
  sed -i "s|^%autochangelog\$|* $changelog_date Project Luma <builds@project-luma.local> - %{version}-%{release}\\
- Rebuilt by Luma from config/desktop/hyprland-sources.txt|" "$spec"
  # Luma's patches: added after the last Source line, applied by the spec's %autosetup -p1.
  patches=()
  for patch in "$repo_root/patches/$name"/0[0-9][0-9][0-9]-*.patch; do
    [ -f "$patch" ] && patches+=("$patch")
  done
  if [ "${#patches[@]}" -gt 0 ]; then
    grep -qE '^%autosetup .*-p1' "$spec" || { printf 'error: %s: patches need %%autosetup -p1\n' "$name" >&2; exit 1; }
    last_source=$(grep -nE '^Source[0-9]*:' "$spec" | tail -n 1 | cut -d: -f1)
    for ((i = ${#patches[@]} - 1; i >= 0; i--)); do
      install -m 0644 "${patches[$i]}" "$top/SOURCES/"
      sed -i "${last_source}a Patch$((9000 + i)):      ${patches[$i]##*/}" "$spec"
    done
  fi
  printf '%s\n' "$name" >>"$work_dir/order.txt"
done <"$sources"
[ "${#names[@]}" -gt 0 ] || { printf 'error: no sources in %s\n' "$sources" >&2; exit 1; }
rm -rf "$work_dir/x"

# Fedora's repositories never provide a package built here.
excludes=$(printf '%s,%s-devel,' "${names[@]}" "${names[@]}")
"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$work_dir" "$builder_container" '
    set -euo pipefail
    architecture=$(rpm --eval "%{_arch}")
    dnf5 -y install rpm-build dnf5-plugins createrepo_c cpio binutils
    mkdir -p repo
    while read -r name; do
      top=$PWD/pkgs/$name
      createrepo_c -q repo
      dnf5 -y --repofrompath=luma-hyprland,"file://$PWD/repo" --setopt=luma-hyprland.gpgcheck=0 --setopt=luma-hyprland.metadata_expire=0 \
        --setopt=fedora.excludepkgs="'"$excludes"'" --setopt=updates.excludepkgs="'"$excludes"'" \
        builddep "$top/SPECS/$name.spec"
      rpmbuild -ba --define "_smp_ncpus_max ${LUMA_BUILD_JOBS:-16}" --define "_topdir $top" "$top/SPECS/$name.spec"
      find "$top/RPMS" -name "*.rpm" ! -name "*-debuginfo-*" ! -name "*-debugsource-*" -exec cp -t repo {} +
    done < order.txt
    # The lock screen sets logind LockedHint (patches/hyprlock).
    v=$(mktemp -d "$PWD/verify.XXXXXX")
    rpm2cpio "$(ls repo/hyprlock-[0-9]*."$architecture".rpm)" >"$v.cpio"
    ( cd "$v" && cpio -idm --quiet <"$v.cpio" )
    # grep reads all its input (no -q): with pipefail, a writer killed by SIGPIPE fails the build.
    strings "$v/usr/bin/hyprlock" | grep -F "logind: LockedHint set to {}" >/dev/null
    rpm -qpl "$(ls pkgs/hyprlock/SRPMS/hyprlock-*.src.rpm)" | grep -x 0001-core-set-logind-LockedHint-while-the-session-is-locked.patch >/dev/null
    rm -rf "$v" "$v.cpio"
  '

rm -rf "$output_dir/RPMS" "$output_dir/SRPMS"
mkdir -p "$output_dir/RPMS" "$output_dir/SRPMS"
find "$work_dir/repo" -maxdepth 1 -name '*.rpm' -exec install -m 0644 -t "$output_dir/RPMS/" {} +
find "$work_dir/pkgs" -path '*/SRPMS/*.src.rpm' -exec install -m 0644 -t "$output_dir/SRPMS/" {} +
( cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS )
printf 'Luma %s packages: %s\n' "$group" "$output_dir"
