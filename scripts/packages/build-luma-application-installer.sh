#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"

architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
[ "$(uname -s)" = Linux ] && [ "$architecture" = "$(uname -m)" ] || {
  printf 'error: build the noarch application installer on a native Fedora Linux builder\n' >&2
  exit 1
}
case "$architecture" in
  x86_64) platform_nevra=$LUMA_DEVELOPER_PLATFORM_X86_64_NEVRA; builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) platform_nevra=$LUMA_DEVELOPER_PLATFORM_AARCH64_NEVRA; builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported application-installer build architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture
platform_rpm=${LUMA_PLATFORM_RPM:-$repo_root/build/packages/luma-developer-platform/$architecture/RPMS/$platform_nevra.rpm}
[ -f "$platform_rpm" ] || { printf 'error: application installer requires the built platform RPM: %s\n' "$platform_rpm" >&2; exit 1; }
for tool in mktemp podman python3 sha256sum tar; do
  command -v "$tool" >/dev/null 2>&1 || { printf 'error: required application-installer build tool is missing: %s\n' "$tool" >&2; exit 1; }
done

output_dir="$repo_root/build/packages/luma-application-installer"
mkdir -p "$(dirname -- "$output_dir")"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
# The tarball mirrors the repository (src/luma-installer and tests/fixtures) because
# the tests find their fixtures by path from the repository root; the spec's
# %autosetup -n points into src/luma-installer.
source_dir="$work_dir/luma-application-installer/src/luma-installer"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS} "$source_dir"
mkdir -p "$rpmbuild_dir/platform"
install -m 0644 "$platform_rpm" "$rpmbuild_dir/platform/"
cp -R "$repo_root/src/luma-installer/luma_installer" "$source_dir/"
cp -R "$repo_root/src/luma-installer/bin" "$repo_root/src/luma-installer/data" \
  "$repo_root/src/luma-installer/tests" "$source_dir/"
cp -R "$repo_root/src/luma-depot/luma_depot" "$source_dir/"
# Exercise the optional Android integration against its actual source without
# introducing a circular installed build dependency or shipping it in Valet.
mkdir -p "$source_dir/tests/dependencies"
cp -R "$repo_root/src/luma-android/luma_android" "$source_dir/tests/dependencies/"
install -m0644 "$repo_root/LICENSES/GPL-3.0-or-later.txt" "$source_dir/tests/dependencies/COPYING.GPL-3.0"

cp "$repo_root/src/luma-depot/data/depot.css" "$source_dir/data/depot.css"
# The redesigned Depot (opt-in until it reaches every flow): its sheet, Luma's own
# screenshots, the category photos and the rooms phones are pictured in.
cp "$repo_root/src/luma-depot/data/depot-redesign.css" "$repo_root/src/luma-depot/data/luma-logo-white.svg" \
  "$source_dir/data/"
cp -R "$repo_root/src/luma-depot/data/screenshots" "$repo_root/src/luma-depot/data/photos" \
  "$repo_root/src/luma-depot/data/rooms" "$repo_root/src/luma-depot/data/wallpapers" "$source_dir/data/"
install -D -m 0644 "$repo_root/src/luma-depot/data/icons/hicolor/scalable/actions/lumaui-code-xml-symbolic.svg" "$source_dir/data/icons/hicolor/scalable/actions/lumaui-code-xml-symbolic.svg"
install -D -m 0644 "$repo_root/src/luma-depot/data/icons/hicolor/scalable/apps/org.projectluma.Depot-tv.svg" \
  "$source_dir/data/icons/hicolor/scalable/apps/org.projectluma.Depot-tv.svg"
# Depot's and Valet's identities for hicolor, the same artwork Depot's Flatpak exports.
for icon in org.projectluma.Depot io.luma.Valet; do
  install -D -m 0644 "$repo_root/assets/icon-theme/Prairie/scalable/apps/$icon.svg" "$source_dir/data/icons/hicolor/scalable/apps/$icon.svg"
done
# Depot's code ships inside this package, so Depot's tests have to come with
# it. They did not, which meant the only package that ships luma_depot could
# not run a single test of it: tools/check-unreached-tests.py found this.
cp "$repo_root/src/luma-depot/tests/"test_*.py "$source_dir/tests/"
install -d "$source_dir/tests/fixtures"
install -m 0644 "$repo_root/tests/fixtures/depot-v70.json" \
  "$repo_root/tests/fixtures/valet-v70.json" "$source_dir/tests/fixtures/"
install -D -m 0644 "$repo_root/tests/fixtures/depot-redesign/world.json" \
  "$source_dir/tests/fixtures/depot-redesign/world.json"
find "$source_dir/luma_depot" "$source_dir/luma_installer" "$source_dir/tests" \
  -type d -name __pycache__ -prune -exec rm -rf {} +
# Project Luma's own listings stay private until each is public; only the seed
# generated from them is packaged, and it leaves every private entry out.
mkdir -p "$work_dir/luma-application-installer/tests/fixtures"
cp -R "$repo_root/tests/fixtures/valet-v70.json" "$work_dir/luma-application-installer/tests/fixtures/"
cp -R "$repo_root/tests/fixtures/valet-v70" "$work_dir/luma-application-installer/tests/fixtures/"
cp -R "$repo_root/tests/fixtures/depot-v70.json" "$work_dir/luma-application-installer/tests/fixtures/"
cp "$repo_root/tests/fixtures/valet-restore.json" "$work_dir/luma-application-installer/tests/fixtures/"
# Tests retain only the public identity projection, not private listing data.
python3 "$repo_root/src/luma-installer/tests/public_first_party_policy.py" \
  --data "$repo_root/src/luma-installer/data" \
  --output "$source_dir/tests/fixtures/depot-public-first-party.json"
rm -f "$source_dir/data/depot-first-party.json" "$source_dir/data/depot-verified.json"
tar -C "$work_dir" -czf "$rpmbuild_dir/SOURCES/luma-application-installer.tar.gz" \
  luma-application-installer
install -m 0644 "$repo_root/LICENSE.md" "$rpmbuild_dir/SOURCES/LICENSE.md"
install -m 0644 "$repo_root/src/luma-shell-state/org.project_luma.shell-state.gschema.xml" \
  "$rpmbuild_dir/SOURCES/"
install -m 0644 "$repo_root/packaging/rpm/luma-application-installer.spec" \
  "$rpmbuild_dir/SPECS/"
chmod -R a+rX "$rpmbuild_dir"

bash "$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$rpmbuild_dir" "$builder_container" '
    set -euo pipefail
    dnf5 -y install platform/*.rpm desktop-file-utils rpm-build shared-mime-info python3-devel python3-gobject python3-cairo flatpak-libs flatpak gnupg2 xdg-dbus-proxy bubblewrap ostree-libs glib2 dconf systemd-rpm-macros gtk4 libadwaita xorg-x11-server-Xvfb dbus-daemon pipewire pipewire-utils
    # GitHub mounts HOME as a shared writable volume. Trust-boundary tests
    # need actual private ancestors; keep their files inside this container.
    check_home=$(mktemp -d /root/luma-installer-check.XXXXXX)
    trap "rm -rf \"$check_home\"" EXIT
    export HOME="$check_home"
    umask 022
    rpmbuild -ba --define "_topdir $PWD" SPECS/luma-application-installer.spec
    rpm_path=$(find RPMS/noarch -name "luma-application-installer-*.rpm" -print -quit)
    test -n "$rpm_path"
    verify=$(mktemp -d)
    cd "$verify"
    rpm2cpio "$OLDPWD/$rpm_path" >payload.cpio
    cpio -idm --quiet <payload.cpio
    rm payload.cpio
    python3 -m py_compile usr/lib/python3*/site-packages/luma_installer/*.py
    test -x usr/bin/luma-installer
    test -x usr/bin/luma-depot
    test -f usr/share/applications/org.projectluma.Depot.desktop
    test -f usr/share/luma/installer/depot-catalog.json
    test -f usr/share/luma/installer/depot-catalog-4.json
    ! grep -Fq "\"visibility\": \"private\"" usr/share/luma/installer/depot-catalog-4.json
    test ! -e usr/share/luma/installer/depot-first-party.json
    test ! -e usr/share/luma/installer/depot-verified.json
    grep -Fq "x-scheme-handler/appstream" usr/share/applications/org.projectluma.Depot.desktop
    test -f usr/share/dbus-1/services/org.projectluma.Depot.service
    test -f usr/lib/systemd/user/luma-depot-provision.service
    test -L usr/lib/systemd/user/graphical-session.target.wants/luma-depot-provision.service
    test -f usr/lib/systemd/user-preset/60-luma-depot.preset
    test -f usr/lib/systemd/user/luma-depot-app-updates.timer
    test -L usr/lib/systemd/user/graphical-session.target.wants/luma-depot-app-updates.timer
    test -f usr/lib/systemd/user/luma-system-app-refresh.service
    grep -Fq "Wants=luma-system-app-refresh.service" usr/lib/systemd/user/luma-depot-app-updates.service
    test -x usr/libexec/luma-system-app-updates
    test -f usr/lib/systemd/system/luma-system-app-updates-prefetch.service
    test -L usr/lib/systemd/system/graphical.target.wants/luma-system-app-updates.service
    test -L usr/lib/systemd/user/graphical-session.target.wants/luma-depot-app-updates-login.service
    # The boot deploy is bounded and can never fail the boot.
    grep -Fq "ExecStart=-/usr/libexec/luma-system-app-updates deploy" usr/lib/systemd/system/luma-system-app-updates.service
    grep -Fq "Before=display-manager.service" usr/lib/systemd/system/luma-system-app-updates.service
    grep -Fq "Exec=luma-depot --view updates" usr/share/applications/org.projectluma.SoftwareUpdate.desktop
    python3 -m py_compile usr/lib/python3*/site-packages/luma_depot/*.py
    test -f usr/lib/python3*/site-packages/luma_depot/firmware_probe.py
    test -f usr/lib/python3*/site-packages/luma_depot/release_notes_sheet.py
    test -f usr/lib/python3*/site-packages/luma_depot/channels.py
    test -f usr/lib/python3*/site-packages/luma_installer/depot_channels.py
    test -f usr/lib/python3*/site-packages/luma_installer/depot_deb_repository.py
    grep -Fq "\"deb_repository\"" usr/share/luma/installer/depot-catalog-4.json
    grep -Fq "snap-install" usr/lib/python3*/site-packages/luma_installer/system_helper.py
    grep -Fq "\"sources\"" usr/share/luma/installer/depot-catalog-4.json
    ! grep -Fq "\"id\": \"sticky-notes\"" usr/share/luma/installer/depot-catalog-4.json
    grep -Fq ".dp-source" usr/share/luma-depot/depot.css
    grep -Fq "def show_release_notes" usr/lib/python3*/site-packages/luma_depot/window.py
    ! grep -Fq "_link_button" usr/lib/python3*/site-packages/luma_depot/window.py
    grep -Fq ".dp-rn-title" usr/share/luma-depot/depot.css
    ! grep -Fq "Fwupd.Client" usr/lib/python3*/site-packages/luma_depot/system_updates.py
    grep -Fq "class FailureWindow" usr/lib/python3*/site-packages/luma_depot/window.py
    grep -Fq "faulthandler.enable" usr/lib/python3*/site-packages/luma_depot/window.py
    grep -Fq "def lifecycle" usr/lib/python3*/site-packages/luma_installer/depot_errors.py
    grep -Fq "GLib.MAXINT" usr/lib/python3*/site-packages/luma_depot/system_updates.py
    # Every listed app draws an icon or its monogram, never an empty box: the
    # icon policy is its own module, the window goes through it, and the
    # application metadata every Flathub icon comes from is downloaded.
    grep -Fq "def choose" usr/lib/python3*/site-packages/luma_installer/depot_icons.py
    grep -Fq "IMAGE_SUFFIXES" usr/lib/python3*/site-packages/luma_installer/depot_icons.py
    grep -Fq "icons.choose_for" usr/lib/python3*/site-packages/luma_depot/window.py
    grep -Fq "def theme_predicate" usr/lib/python3*/site-packages/luma_depot/icons.py
    grep -Fq "def request_metadata" usr/lib/python3*/site-packages/luma_depot/native_metadata.py
    grep -Fq "def retry_now" usr/lib/python3*/site-packages/luma_depot/media.py
    ! grep -Fq "Gtk.Image.new_from_file" usr/lib/python3*/site-packages/luma_depot/window.py
    test -f usr/lib/systemd/system/luma-depot-appstream.service
    test -f usr/lib/systemd/system/luma-depot-appstream.timer
    test -L usr/lib/systemd/system/timers.target.wants/luma-depot-appstream.timer
    # A first boot with no network must not leave a failed unit behind.
    grep -Fq "ExecStart=-/usr/bin/flatpak" usr/lib/systemd/system/luma-depot-appstream.service
    grep -Fq "def restart_outcome" usr/lib/python3*/site-packages/luma_installer/depot_system_update.py
    test -x usr/bin/luma-appctl
    test -x usr/bin/luma-capsule-launch
    grep -Fq "def capsule_declared_schemes" usr/lib/python3*/site-packages/luma_installer/desktop.py
    grep -Fq "SYSTEM_SCHEMES = frozenset" usr/lib/python3*/site-packages/luma_installer/desktop.py
    test -x usr/libexec/luma-installer-system
    test -x usr/lib/systemd/system-generators/luma-snap-mount-generator
    sh -n usr/lib/systemd/system-generators/luma-snap-mount-generator
    test -f usr/lib/systemd/system/luma-installer-reconcile.service
    test -L usr/lib/systemd/system/multi-user.target.wants/luma-installer-reconcile.service
    test ! -e snap
    test ! -e usr/lib/systemd/system/snap.mount
    ! grep -Fq '"snap.mount"' usr/lib/python3*/site-packages/luma_installer/system_helper.py
    grep -Fq "application/vnd.debian.binary-package" usr/share/applications/org.projectluma.ApplicationInstaller.desktop
    grep -Fq "auth_admin_keep" usr/share/polkit-1/actions/org.projectluma.application-installer.policy
  '

rm -rf "$output_dir"
install -d -m 0755 "$output_dir/RPMS/noarch" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir"/RPMS/noarch/*.rpm "$output_dir/RPMS/noarch/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.rpm "$output_dir/SRPMS/"
(
  cd "$output_dir"
  find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS
)
printf 'Luma application installer package: %s\n' "$output_dir"
