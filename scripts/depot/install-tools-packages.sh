#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Shared keyless Fedora builder tooling; normal repository signature checks apply.
#
#   install-tools-packages.sh [RPM...]
#
# tools-container.sh passes Luma's flatpak, flatpak-libs and
# flatpak-session-helper RPMs (patches/flatpak): they are installed first and
# Fedora's builds of those names are excluded, so flatpak-builder and the rest
# resolve against them. Without arguments (keyless CI probes, which never
# prune or sign) Fedora's flatpak is installed.
set -euo pipefail
local_packages=(flatpak flatpak-libs)
exclude=()
if [ "$#" -gt 0 ]; then
  dnf5 -q -y install "$@"
  excluded=$(rpm -qp --qf '%{NAME},' "$@")
  exclude=(--exclude="${excluded%,}")
  local_packages=()
fi
dnf5 -q -y install "${exclude[@]}" "${local_packages[@]}" \
  flatpak-builder flatpak-module-tools ostree minisign \
  appstream appstream-compose createrepo_c gnupg2 pinentry \
  python3-pyyaml python3-requests python3-pytest git-core rsync jq \
  desktop-file-utils librsvg2-tools util-linux zstd tar findutils which python3-pillow cpio \
  dnf5-plugins rclone s3cmd
