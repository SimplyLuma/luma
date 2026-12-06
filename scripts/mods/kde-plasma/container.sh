#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Builds the kde-plasma Mod's system extension. Runs inside registry.fedoraproject.org/fedora:<release>
# (scripts/mods/kde-plasma/build.sh starts it) with:
#   /src   this repository, read-only
#   /w     the work directory (dnf cache, out/); /w/base holds the base OS's rpm database (rpm/), os-release,
#          SELinux file contexts (selinux/) and /usr and /opt listing (usr.txt), from the OS commit the Mod
#          is built against
# Output in /w/out: kde-plasma.raw (erofs sysext, /usr only) and the lists that describe it.
#
# The Mod is Fedora's signed Plasma packages resolved against the base's rpm database with the base's builds
# fixed, so it carries only what the base lacks and never a second build of a base package (noscripts, no
# docs, no weak deps); when Plasma needs a newer base build the build stops and lists it. It never writes
# /etc (no confext): Plasma's /etc/xdg defaults move to the Mod's own config dir, read only by its session
# (plasma-session), and its PAM services to /usr/lib/pam.d. Its MIME and GSettings data ship as inputs only
# (XML): a regenerated cache would shadow the base's while merged. scripts/mods/check-layer.py refuses any
# layer path that shadows a base path and any generated cache.
set -euo pipefail
MOD_NAME=kde-plasma
MOD=/usr/share/luma/mods/$MOD_NAME
SRC=/src; CONF=$SRC/config/mods/$MOD_NAME
# The trees live in the container's own filesystem: a host work dir's default ACLs, group or setgid would
# end up on the layer's directories.
W=/w; B=$W/base; R=/build/root; P=/build/tree; O=$W/out
rm -rf "$R" "$P" "$O"; mkdir -p "$R/usr/lib/sysimage/rpm" "$O"
cp -a "$B/rpm/." "$R/usr/lib/sysimage/rpm/"
rpm --root "$R" -qa --qf '%{NAME}\n' | sort > "$O/base-names.txt"
[ "$(wc -l < "$O/base-names.txt")" -gt 1000 ] || { echo "base rpm database not read"; exit 4; }
. /etc/os-release
base_fedora=$(rpm --root "$R" -q --qf '%{VERSION}' fedora-repos)
[ "$base_fedora" = "$VERSION_ID" ] || { echo "base is Fedora $base_fedora, builder is Fedora $VERSION_ID"; exit 4; }
dnf5 -y -q install erofs-utils python3 rpm-build cpio >> "$O/tools.log"

# Fedora's ibus requires ibus-panel at its own EVR whenever plasma-workspace is installed (a rich dependency).
# Until the base's ibus build ships ibus-panel, the Mod carries Fedora's signed ibus-panel files repackaged
# at the base's ibus EVR.
if rpm --root "$R" -q --quiet ibus && ! rpm --root "$R" -q --quiet ibus-panel; then
  iver=$(rpm --root "$R" -q --qf '%{VERSION}' ibus); irel=$(rpm --root "$R" -q --qf '%{RELEASE}' ibus)
  isa=$(rpm --eval '%{_isa}')
  I=$(mktemp -d); dnf5 -q download --destdir="$I" "ibus-panel-$iver" --setopt=cachedir="$W/cache" >> "$O/tools.log"
  rpm -K "$I"/ibus-panel-*.rpm
  cat > "$I/ibus-panel.spec" <<SPEC
Name: ibus-panel
Version: $iver
Release: $irel
Summary: Fedora ibus-panel at the base's ibus EVR
License: LGPL-2.1-or-later
AutoReqProv: no
Provides: ibus-panel$isa = $iver-$irel
%description
Fedora's ibus-panel files at the base's ibus EVR.
%install
cd %{buildroot} && rpm2cpio $I/ibus-panel-$iver-*.rpm | cpio -idm --quiet
find %{buildroot} -type f -o -type l | sed "s|^%{buildroot}||" > $I/files
%files -f $I/files
SPEC
  rpmbuild -bb --define "_topdir $I/top" --define "dist %{nil}" "$I/ibus-panel.spec" >> "$O/tools.log"
  rpm --root "$R" -i --nodeps --noscripts "$I"/top/RPMS/*/ibus-panel-*.rpm
  echo "ibus-panel $iver-$irel (Fedora files at the base's ibus EVR)" > "$O/stand-ins.txt"
fi

# Fedora's signed packages only; gpgcheck stays on (repository default). kde-gtk-config is excluded: its kded
# module writes GNOME's and GTK's settings (rule 9). Only the CPU's own architecture (no multilib).
dnf=(dnf5 --installroot="$R" --use-host-config --releasever="$VERSION_ID" --setopt=cachedir="$W/cache"
     --setopt=install_weak_deps=False --setopt=tsflags=noscripts,nodocs --exclude=kde-gtk-config --exclude='*.i686')
want=$(grep -v '^#' "$CONF/packages.txt")
# The base's package set is fixed: every repository build of a package the base has, other than the base's own
# build, is excluded. The solver then picks Plasma builds that work with the base as it is (best=False lets it
# take an older build when the newest needs more), and the Mod never carries a second build of a base package.
rpm --root "$R" -qa --qf '%{NAME} %{VERSION}-%{RELEASE}\n' | sort -u > "$O/base-evr.txt"
"${dnf[@]}" -q repoquery --available --qf '%{name} %{version}-%{release} %{name}-%{version}-%{release}.%{arch}\n' \
  > "$O/available.txt"
awk 'NR == FNR {base[$1 " " $2] = 1; name[$1] = 1; next} ($1 in name) && !(($1 " " $2) in base) {print $1, $3}' \
  "$O/base-evr.txt" "$O/available.txt" | sort -u > "$O/base-lock.txt"
mapfile -t lock < <(awk '{print "--exclude=" $2}' "$O/base-lock.txt")
if ! "${dnf[@]}" -y --setopt=best=False --setopt=keepcache=True "${lock[@]}" install $want > "$O/transaction.txt" 2>&1; then
  cat "$O/transaction.txt"
  # Plasma needs a newer build of some base package. The unfixed solver names the candidates; one is needed
  # when Plasma does not resolve with it alone fixed at the base build. List those (an update for the base)
  # and ship nothing.
  "${dnf[@]}" --assumeno install $want > "$O/transaction-unlocked.txt" 2>&1 || true
  awk '/^Upgrading:/{f=1;next} /^[A-Z][a-z]+( [a-z]+)*:/{f=0}
       f && /^ [a-z0-9]/{p=$1; v=$3} f && /^ +replacing /{print p, $4, v}' "$O/transaction-unlocked.txt" > "$O/candidates.txt"
  echo "# package base-build needed-build: Plasma needs a newer build than the base has (update the base)" \
    > "$O/base-updates-needed.txt"
  while read -r name have need; do
    mapfile -t only < <(awk 'NR == FNR {free[$1] = 1; next} !($1 in free) {print "--exclude=" $2}' \
      <(awk -v n="$name" '$1 != n {print $1}' "$O/candidates.txt") "$O/base-lock.txt")
    "${dnf[@]}" --setopt=best=False "${only[@]}" --assumeno install $want > "$O/only-$name.txt" 2>&1 || true
    grep -q '^Transaction Summary:' "$O/only-$name.txt" && continue
    echo "$name $have $need"
    grep -E '^ *- ' "$O/only-$name.txt" | grep -v 'filtered out by exclude' | sed 's/^ *- /  why: /' | sort -u
  done < "$O/candidates.txt" >> "$O/base-updates-needed.txt"
  cat "$O/base-updates-needed.txt"
  echo "REFUSED: Plasma needs base updates (base-updates-needed.txt)"; exit 7
fi
cat "$O/transaction.txt"
# The transaction may only add packages.
if grep -E '^ *(Upgrading|Downgrading|Reinstalling|Removing|Replacing):' "$O/transaction.txt"; then
  echo "REFUSED: base package changed"; exit 3; fi
rpm --root "$R" -qa --qf '%{NAME}\n' | sort | comm -13 "$O/base-names.txt" - > "$O/added-packages.txt"
if grep -qx kde-gtk-config "$O/added-packages.txt" || find "$R/usr" -path '*/kded/gtkconfig.so' | grep -q .; then
  echo "REFUSED: kde-gtk-config writes the settings of another session"; exit 5; fi
[ ! -d "$R/usr/lib/sysusers.d" ] || ls "$R/usr/lib/sysusers.d/" > "$O/sysusers.txt"

# The tree: /usr only.
mkdir -p "$P"; cp -a "$R/usr" "$P/"; rm -rf "$P/usr/lib/sysimage"
mkdir -p "$P$MOD/xdg"
# MIME and GSettings data: the inputs only (package and schema XML, at their usual places). The base's
# compiled caches are Luma's; the Mod ships no regenerated copy (scripts/mods/check-layer.py refuses one).
{ find "$P/usr/share/mime" -mindepth 1 ! -path "$P/usr/share/mime/packages" ! -path "$P/usr/share/mime/packages/*.xml" || true
  find "$P/usr/share/glib-2.0/schemas" -mindepth 1 ! -name '*.xml' ! -name '*.override' || true; } 2>/dev/null |
  sort -r | tee "$O/caches-dropped.txt" | while read -r f; do rm -rf "$f"; done
{ ls "$P/usr/share/mime/packages" 2>/dev/null | sed 's/^/mime: /'
  ls "$P/usr/share/glib-2.0/schemas" 2>/dev/null | sed 's/^/schema: /'; } > "$O/cache-inputs.txt"
# /etc: Plasma's xdg defaults -> the Mod's config dir; PAM services (kscreenlocker, kcheckpass) -> the vendor
# dir PAM also reads; anything else is dropped and listed.
[ -d "$R/etc/xdg" ] && cp -a "$R/etc/xdg/." "$P$MOD/xdg/"
[ -d "$R/etc/pam.d" ] && { mkdir -p "$P/usr/lib/pam.d"; cp -a "$R/etc/pam.d/." "$P/usr/lib/pam.d/"; }
(cd "$R/etc" && find . -mindepth 1 \( -path ./xdg -o -path './xdg/*' -o -path ./pam.d -o -path './pam.d/*' \) -prune -o -print | sort) > "$O/etc-dropped.txt"

# Units the packages enable on targets every session or the system reaches (default.target.wants ...) would
# run in Prairie too: user units move to plasma-workspace.target (Plasma sessions only); anything else refuses.
U=$P/usr/lib/systemd/user
for link in "$U"/default.target.wants/* "$U"/graphical-session.target.wants/*; do
  [ -L "$link" ] || continue
  mkdir -p "$U/plasma-workspace.target.wants"; mv "$link" "$U/plasma-workspace.target.wants/"
  rmdir --ignore-fail-on-non-empty "${link%/*}"; echo "user unit ${link##*/}: plasma-workspace.target" >> "$O/units-moved.txt"
done
if find "$P/usr/lib/systemd" -path '*.wants/*' -o -path '*.requires/*' | grep -v '/systemd/user/plasma-[a-z-]*\.target\.wants/'; then
  echo "REFUSED: units enabled outside Plasma's own targets"; exit 8; fi

# The Mod's own files (config/mods/kde-plasma/layer/sysext), then its two Breeze look-and-feel packages:
# KDE's Breeze and Breeze Dark, unchanged but for the panel layout.
cp -r --preserve=mode,timestamps,links "$CONF/layer/sysext/." "$P/"
# Modes as git records them (0644, or 0755 for programs and directories), whatever the checkout's umask.
(cd "$CONF/layer/sysext" && find . -mindepth 1) | while read -r f; do
  if [ -d "$P/$f" ] || [ -x "$CONF/layer/sysext/$f" ]; then chmod 0755 "$P/$f"; else chmod 0644 "$P/$f"; fi
done
for v in breeze breezedark; do
  L=$P/usr/share/plasma/look-and-feel
  [ -f "$L/org.kde.$v.desktop/metadata.json" ] || { echo "KDE's $v look-and-feel package is missing"; exit 4; }
  cp -a --update=none "$L/org.kde.$v.desktop/contents" "$L/org.projectluma.plasma.$v.desktop/"
  install -m 0644 "$CONF/panel-layout.js" "$L/org.projectluma.plasma.$v.desktop/contents/layouts/org.kde.plasma.desktop-layout.js"
done
# Session files: Plasma, through plasma-session (the Mod's config dirs first).
n=0
for f in "$P"/usr/share/wayland-sessions/*.desktop "$P"/usr/share/xsessions/*.desktop; do
  [ -f "$f" ] && grep -q '^Exec=.*startplasma' "$f" || continue
  sed -i "s|^Exec=|Exec=/usr/libexec/luma-mod-$MOD_NAME/plasma-session |" "$f"; n=$((n + 1))
done
[ "$n" -gt 0 ] || { echo "no Plasma session file"; exit 4; }

. "$B/os-release"
mkdir -p "$P/usr/lib/extension-release.d"
printf 'ID=%s\nVERSION_ID=%s\nSYSEXT_SCOPE=system\nSYSEXT_ID=%s\n' "$ID" "$VERSION_ID" "$MOD_NAME" \
  > "$P/usr/lib/extension-release.d/extension-release.$MOD_NAME"

# Directory metadata of the layer wins over the base's while merged: no build-host group, no setgid, and
# every directory the base has keeps the base's mode and owner. Refuse whatever still would change the base.
G=$(stat -c %g "$W")
[ "$G" = 0 ] || find "$P" -group "$G" -exec chgrp -h 0 {} +
find "$P" -type d -perm -2000 -exec chmod g-s {} +
python3 -I "$SRC/scripts/mods/check-layer.py" "$P" --base "$B/usr.txt" $([ "$G" = 0 ] || echo --build-group "$G")

(cd "$P" && find . -mindepth 1 | sort) > "$O/files-sysext.txt"
mkfs.erofs --quiet -zlz4hc -T0 --file-contexts="$B/selinux/file_contexts" "$O/$MOD_NAME.raw" "$P"
(cd "$O" && sha256sum "$MOD_NAME.raw" > "$MOD_NAME.raw.sha256")
grep -h '^Exec=' "$P"/usr/share/wayland-sessions/*.desktop
echo "$(wc -l < "$O/added-packages.txt") packages, $(wc -l < "$O/files-sysext.txt") paths, $(du -sm --apparent-size "$P" | cut -f1) MiB tree"
ls -l "$O/$MOD_NAME.raw"; cat "$O/$MOD_NAME.raw.sha256"
