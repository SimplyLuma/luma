#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Host driver for session.sh on luma-build: one throwaway container, run under
# luma-heavy. The system Flatpak installation (org.freedesktop.Platform and
# Sdk 25.08) is mounted read-only.   run.sh <tree> <baseline luma-context.c> <evidence dir>
set -euo pipefail
src=$(realpath "$1"); baseline=$(realpath "$2"); evidence=$(realpath -m "$3")
cache=${DNF_CACHE:-/srv/dev-storage/projects/presentation-portal/dnf-cache}
mkdir -p "$evidence" "$cache"
exec podman run --rm --privileged --security-opt label=disable --pull=never \
  --name presentation-portal-it -v "$src:$src:ro" -v "$baseline:$baseline:ro" -v "$evidence:$evidence" \
  -v /var/lib/flatpak:/var/lib/flatpak:ro -v "$cache:/var/cache/libdnf5" \
  -e SRC="$src" -e BASELINE="$baseline" -e EVIDENCE="$evidence" \
  registry.fedoraproject.org/fedora:44 bash -c '
    dnf5 -y -q --setopt=keepcache=true install flatpak xdg-desktop-portal xdg-desktop-portal-gtk \
      python3-gobject dbus-daemon dbus-tools glib2 xorg-x11-server-Xvfb gsettings-desktop-schemas \
      gcc glib2-devel gtk4-devel libadwaita-devel >/dev/null &&
    rpm -q xdg-desktop-portal xdg-desktop-portal-gtk flatpak | tee "$EVIDENCE/versions.txt" &&
    bash "$SRC/tests/integration/presentation-portal/unit.sh" &&
    bash "$SRC/tests/integration/presentation-portal/session.sh"'
