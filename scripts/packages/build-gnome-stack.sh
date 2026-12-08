#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# The GNOME desktop Mod's stock GNOME (config/mods/gnome, packaging/rpm/luma-mod-gnome-stack.spec): Fedora
# 44's gtk4, libadwaita, mutter, gnome-shell, nautilus, gnome-control-center and xdg-desktop-portal-gnome,
# from the source RPMs pinned in config/desktop/gnome-stack-sources.txt, each built with Fedora's own spec
# (its patches, its meson options) and none of Luma's patches, under /usr/lib/luma-mod-gnome. Built in order in one one-shot
# Fedora container, each project against the ones before it; every program and library finds the stack's
# libraries first by RUNPATH. One RPM: build/packages/luma-mod-gnome-stack/<arch>/RPMS.
#
# Files a project installs outside the prefix (systemd user units, udev rules, polkit actions read from the
# system's own directories) are not part of the stack: user units are kept under
# share/luma-mod-gnome-stack/systemd-user for the Mod to derive its own from, the rest is listed in
# outside-prefix.txt and left out.

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
package=luma-mod-gnome-stack
sources=$repo_root/config/desktop/gnome-stack-sources.txt

for tool in curl mktemp podman sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || { printf 'error: required %s build tool is missing: %s\n' "$package" "$tool" >&2; exit 1; }
done
[ "$(uname -s)" = Linux ] || { printf 'error: build %s on a Fedora Linux builder\n' "$package" >&2; exit 1; }

architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported %s architecture: %s\n' "$package" "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture
# The stack is installed into the builder's own /usr/lib/luma-mod-gnome as it builds: never a shared,
# cached builder container.
export LUMA_RPM_BUILDER_MODE=build

cache_dir=$repo_root/build/cache/srpm
output_dir=$repo_root/build/packages/$package/$architecture
mkdir -p "$cache_dir" "$output_dir"
work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
mkdir -p "$work_dir/srpms"
order=()
while read -r srpm sha; do
  case $srpm in ''|'#'*) continue ;; esac
  # NAME-VERSION-RELEASE.src.rpm, from Fedora's Koji.
  nvr=${srpm%.src.rpm}; rel=${nvr##*-}; nv=${nvr%-*}; ver=${nv##*-}; name=${nv%-*}
  [ -f "$cache_dir/$srpm" ] ||
    curl -fL --retry 3 -o "$cache_dir/$srpm" "https://kojipkgs.fedoraproject.org/packages/$name/$ver/$rel/src/$srpm"
  printf '%s  %s\n' "$sha" "$cache_dir/$srpm" | sha256sum --check --status ||
    { printf 'error: %s source RPM checksum mismatch\n' "$srpm" >&2; exit 1; }
  cp "$cache_dir/$srpm" "$work_dir/srpms/"
  order+=("$name:$srpm")
done < "$sources"
[ "${#order[@]}" = 7 ] || { printf 'error: %s: expected 7 sources\n' "$sources" >&2; exit 1; }
install -m 0644 "$repo_root/packaging/rpm/$package.spec" "$work_dir/"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$work_dir" "$builder_container" '
set -euo pipefail
w=$PWD
P=/usr/lib/luma-mod-gnome
jobs=${LUMA_BUILD_JOBS:-16}
dnf5 -y -q upgrade --refresh
dnf5 -y -q install rpm-build dnf5-plugins cpio patchelf binutils file
mkdir -p "$w/stage$P" "$w/logs" "$P"
: > "$w/outside-prefix.txt"
export PKG_CONFIG_PATH=$P/lib64/pkgconfig:$P/share/pkgconfig
export LD_LIBRARY_PATH=$P/lib64:$P/lib64/mutter-18:$P/lib64/gnome-shell
export XDG_DATA_DIRS=$P/share:/usr/local/share:/usr/share
relocate=(--define "_prefix $P" --define "_exec_prefix $P" --define "_bindir $P/bin" --define "_sbindir $P/sbin"
          --define "_libdir $P/lib64" --define "_libexecdir $P/libexec" --define "_datadir $P/share"
          --define "_includedir $P/include" --define "_sysconfdir $P/etc" --define "_mandir $P/share/man"
          --define "_infodir $P/share/info" --define "_docdir $P/share/doc" --define "_smp_build_ncpus $jobs"
          --define "_userunitdir $P/lib/systemd/user"
          --define "debug_package %{nil}")
for entry in '"${order[*]}"'; do
  name=${entry%%:*}; srpm=${entry#*:}
  t=$w/t-$name; br=$w/br-$name
  rpm -i --define "_topdir $t" "$w/srpms/$srpm"
  dnf5 -y -q builddep "$t/SPECS/$name.spec" > "$w/logs/$name-builddep.log" 2>&1 ||
    { tail -40 "$w/logs/$name-builddep.log"; exit 1; }
  echo "== $name: rpmbuild -bi (Fedora spec, prefix $P)"
  # rpmbuild -bi also checks the spec'"'"'s file list, after %install: a file Fedora'"'"'s list names at a system path
  # the relocated build put elsewhere is not found. Only such misses are accepted (listed); the install is whole.
  if ! rpmbuild -bi --nocheck --define "_topdir $t" --buildroot "$br" "${relocate[@]}" "$t/SPECS/$name.spec" \
      > "$w/logs/$name.log" 2>&1; then
    sed -n "/^RPM build errors:/,\$p" "$w/logs/$name.log" | sed 1d > "$w/logs/$name-errors.txt"
    if ! grep -q "^RPM build errors:" "$w/logs/$name.log" || grep -v "^ *File not found: " "$w/logs/$name-errors.txt" | grep -q .; then
      tail -80 "$w/logs/$name.log"; exit 1
    fi
    echo "$name: $(wc -l < "$w/logs/$name-errors.txt") files of Fedora'"'"'s list not at their Fedora path (logs/$name-errors.txt)"
  fi
  [ -d "$br$P" ] || { echo "$name installed nothing under $P"; exit 1; }
  # User units (systemd'"'"'s user unit dir under the prefix, or the system'"'"'s): kept for the Mod to derive its
  # own from; anything else outside the prefix is listed and left out.
  for units in "$br$P/lib/systemd/user" "$br/usr/lib/systemd/user"; do
    [ -d "$units" ] || continue
    mkdir -p "$br$P/share/luma-mod-gnome-stack/systemd-user"
    cp -a "$units/." "$br$P/share/luma-mod-gnome-stack/systemd-user/"
  done
  rm -rf "$br$P/lib/systemd"
  (cd "$br" && find . \( -type f -o -type l \) ! -path ".$P/*" | sed "s|^\.|$name |") >> "$w/outside-prefix.txt"
  cp -a "$br$P/." "$P/"
  cp -a "$br$P/." "$w/stage$P/"
  rm -rf "$br" "$t/BUILD"
done

S=$w/stage$P
# Runtime only: no headers, pkg-config, GIR XML, static libraries, documentation or tests, no demos.
rm -rf "$S/include" "$S/lib64/pkgconfig" "$S/share/pkgconfig" "$S/share/gir-1.0" "$S/share/doc" "$S/share/man" \
  "$S/share/gtk-doc" "$S/share/installed-tests" "$S/libexec/installed-tests" "$S/share/aclocal"
find "$S" \( -name "*.a" -o -name "*.la" -o -name "*.gir" \) -delete
for demo in gtk4-demo gtk4-demo-application gtk4-widget-factory gtk4-print-editor gtk4-node-editor gtk4-icon-editor \
    adwaita-1-demo; do
  rm -f "$S/bin/$demo"; done
# mutter'"'"'s test library (it alone needs umockdev) and its development kit.
rm -f "$S"/lib64/libmutter-test-18.so* "$S/lib64/mutter-18/MetaTest-18.typelib" "$S/libexec/mutter-devkit" \
  "$S/share/glib-2.0/schemas/org.gnome.mutter.devkit.gschema.xml" "$S/share/glib-2.0/schemas/org.gtk.Demo4.gschema.xml"
for id in org.gtk.Demo4 org.gtk.WidgetFactory4 org.gtk.PrintEditor4 org.gtk.gtk4.NodeEditor org.gtk.Shaper \
    org.gnome.Adwaita1.Demo org.gnome.Mutter.Mdk; do
  rm -f "$S/share/applications/$id.desktop" "$S/share/metainfo/$id.appdata.xml" "$S/share/metainfo/$id.metainfo.xml"
  find "$S/share/icons" -name "$id*" -delete 2>/dev/null || true
done
find "$S" -depth -type d -empty -delete

# Every ELF file finds the stack first (RUNPATH), whatever it had.
rp=$P/lib64:$P/lib64/mutter-18:$P/lib64/gnome-shell
find "$S" -type f -print0 | while IFS= read -r -d "" f; do
  [ "$(head -c4 "$f" | od -An -c | tr -d " ")" = "177ELF" ] || continue
  old=$(patchelf --print-rpath "$f" 2>/dev/null || true)
  patchelf --set-rpath "$rp${old:+:$old}" "$f"
done
# Proof: the stack programs take the stack libraries, not the base system'"'"'s.
unset LD_LIBRARY_PATH
cp -a "$S/." "$P/"
ldd "$P/bin/gnome-shell" | grep -E "libmutter-18\.so.* => $P/lib64/libmutter-18" >/dev/null
for prog in bin/nautilus bin/gnome-control-center libexec/xdg-desktop-portal-gnome; do
  ldd "$P/$prog" | grep -E "libgtk-4\.so\.1 => $P/lib64/" >/dev/null || { echo "$prog: libgtk-4 not from $P"; ldd "$P/bin/$prog"; exit 1; }
done
for prog in bin/nautilus bin/gnome-control-center libexec/xdg-desktop-portal-gnome; do
  ldd "$P/$prog" | grep -E "libadwaita-1\.so\.0 => $P/lib64/" >/dev/null || { echo "$prog: libadwaita not from $P"; exit 1; }
done

# The stack'"'"'s own sonames: never required from (or provided to) anything else.
sonames=$(find "$S" -name "*.so*" -type f -exec readelf -d {} + 2>/dev/null | sed -n "s/.*Library soname: \[\(.*\)\.so.*\]/\1/p" |
  sort -u | sed "s/[.+]/\\\\&/g" | paste -sd "|")
[ -n "$sonames" ] || { echo "no sonames found"; exit 1; }
license=$(for f in "$w"/srpms/*.src.rpm; do rpm -qp --qf "(%{LICENSE})\n" "$f"; done | paste -sd "|" | sed "s/|/ AND /g")
rpmbuild -bb --define "_topdir $w/pkg" --define "stage $w/stage" --define "stack_license $license" \
  --define "private_sonames $sonames" "$w/'"$package"'.spec" > "$w/logs/package.log" 2>&1 || { tail -40 "$w/logs/package.log"; exit 1; }
rpm=$(ls "$w"/pkg/RPMS/*/'"$package"'-*.rpm)
rpm -qp --requires "$rpm" > "$w/requires.txt"
rpm -qp --provides "$rpm" > "$w/provides.txt"
! grep -E "^($sonames)\.so|umockdev" "$w/requires.txt"
cat "$w/requires.txt"; ls -l "$rpm"
'

rm -rf "$output_dir/RPMS" "$output_dir/logs"
mkdir -p "$output_dir/RPMS" "$output_dir/logs"
install -m 0644 "$work_dir"/pkg/RPMS/*/"$package"-*.rpm "$output_dir/RPMS/"
install -m 0644 "$work_dir"/outside-prefix.txt "$work_dir"/requires.txt "$work_dir"/provides.txt "$work_dir"/logs/*.log "$output_dir/logs/"
( cd "$output_dir" && find RPMS -type f -name '*.rpm' -exec sha256sum {} + | sort > SHA256SUMS )
printf 'Luma %s packages: %s\n' "$package" "$output_dir"
