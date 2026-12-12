#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Builds a desktop Mod's system extension (MOD_NAME: kde-plasma, cosmic). Runs inside
# registry.fedoraproject.org/fedora:<release> (scripts/mods/desktop/build.sh starts it) with:
#   /src   this repository, read-only
#   /w     the work directory (dnf cache, out/); /w/base holds the base OS's rpm database (rpm/), os-release,
#          SELinux file contexts (selinux/) and /usr and /opt listing (usr.txt), from the OS commit the Mod
#          is built against
# Output in /w/out: MOD_NAME.raw (erofs sysext, /usr only), MOD_NAME.json (the Mods engine's record of it,
# scripts/mods/desktop/engine-manifest.py) and the lists that describe it.
#
# The Mod is Fedora's signed packages (config/mods/MOD_NAME/packages.txt) resolved against the base's rpm
# database with the base's builds fixed, so it carries only what the base lacks and never a second build of a
# base package (noscripts, no docs, no weak deps); when the desktop needs a newer base build the build stops
# and lists it. It never writes /etc (no confext): /etc/xdg defaults move to the Mod's own config dir, read
# only by its session (the session wrapper), and its PAM services to /usr/lib/pam.d. Its MIME and GSettings
# data ship as inputs only (XML): a regenerated cache would shadow the base's while merged.
# scripts/mods/check-layer.py refuses any layer path that shadows a base path and any generated cache.
#
# config/mods/MOD_NAME/:
#   desktop-mod.conf  DESKTOP (the session's XDG_CURRENT_DESKTOP), SESSION_EXEC (session files whose Exec= runs
#                     it are the Mod's), SESSION_WRAPPER (program in /usr/libexec/luma-mod-MOD_NAME/ that starts
#                     them; empty: started as Fedora ships them), SESSION_TARGET (user target the packages' units
#                     enabled on shared targets move to), SESSION_TARGETS_RE (.wants dirs allowed),
#                     EXCLUDE (packages never installed), REFUSE_PATHS (/usr globs the layer must not have),
#                     DROP_PATHS (package paths left out of the layer and listed: settings that would act
#                     outside the Mod's sessions, e.g. polkit rules)
#                     LUMA_BUILDS (packages the Mod takes at Luma's build instead of Fedora's: their
#                     repository-only pins in config/desktop/repository-packages.txt, RPMs from build.sh
#                     --luma-rpms; also when split.txt names them)
#   packages.txt      what to install
#   split.txt         optional: "PACKAGE [PATH ...]" per line. A package the desktop's packages require but
#                     whose files are, all or but the PATHs, not the desktop's (an app that stays an app, a
#                     display manager): Fedora's signed package is checked, and a stand-in at its EVR with its
#                     provides and only the PATHs takes its place, so what only the rest needs stays out too
#   layer/sysext/     the Mod's own files
#                     PRESENTATIONS (where the Mods engine offers it: desktop, tablet, mobile; default
#                     (desktop tablet), a mobile shell (mobile tablet))
#                     SESSION_CHECK_ALLOW (layer paths check-session-scope.py accepts, each with its reason)
#   manifest.json     also "session_scoped_settings": dconf paths its shell may change in its own sessions
#                     (saved and put back around each session, luma_mods/session_scope.py)
#   build-hook.sh     optional, sourced after the Mod's own files are in the tree ($P)
set -euo pipefail
umask 022
: "${MOD_NAME:?}"
case $MOD_NAME in -*|*/*|.*) echo "bad Mod name"; exit 2 ;; esac
MOD=/usr/share/luma/mods/$MOD_NAME
SRC=/src; CONF=$SRC/config/mods/$MOD_NAME
DESKTOP= SESSION_EXEC= SESSION_WRAPPER= SESSION_TARGET= SESSION_TARGETS_RE=; EXCLUDE=(); REFUSE_PATHS=(); DROP_PATHS=(); LUMA_BUILDS=()
PRESENTATIONS=(desktop tablet); SESSION_CHECK_ALLOW=()
. "$CONF/desktop-mod.conf"
for v in DESKTOP SESSION_EXEC SESSION_TARGET SESSION_TARGETS_RE; do
  [ -n "${!v}" ] || { echo "desktop-mod.conf: $v is not set"; exit 4; }; done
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
# Fedora's updates repository holds only the newest build of a package. When it moved past the base (Qt 6.11.3
# over a base with 6.11.2), the desktop's other packages at the base's version are only in the updates archive.
dnf5 -y -q install fedora-repos-archive >> "$O/tools.log"

# Fedora's signed packages only; gpgcheck stays on for every repository package (the stand-ins below are
# Fedora's checked files, packaged here). Excluded packages (EXCLUDE) never come in. Only the CPU's own
# architecture (no multilib).
dnf=(dnf5 --installroot="$R" --use-host-config --releasever="$VERSION_ID" --setopt=cachedir="$W/cache"
     --setopt=install_weak_deps=False --setopt=tsflags=noscripts,nodocs --exclude='*.i686')
for e in "${EXCLUDE[@]}"; do dnf+=(--exclude="$e"); done
want=$(grep -v '^#' "$CONF/packages.txt")
# The base's package set is fixed: every repository build of a package the base has, other than the base's own
# build, is excluded. The solver then picks builds that work with the base as it is (best=False lets it take an
# older build when the newest needs more), and the Mod never carries a second build of a base package.
rpm --root "$R" -qa --qf '%{NAME} %{VERSION}-%{RELEASE}\n' | sort -u > "$O/base-evr.txt"
"${dnf[@]}" -q repoquery --available --qf '%{name} %{version}-%{release} %{name}-%{version}-%{release}.%{arch}\n' \
  > "$O/available.txt"
awk 'NR == FNR {base[$1 " " $2] = 1; name[$1] = 1; next} ($1 in name) && !(($1 " " $2) in base) {print $1, $3}' \
  "$O/base-evr.txt" "$O/available.txt" | sort -u > "$O/base-lock.txt"
mapfile -t lock < <(awk '{print "--exclude=" $2}' "$O/base-lock.txt")
: > "$O/stand-ins.txt"

# standin NAME VERSION RELEASE SUMMARY RPM [PATH ...]: Fedora's signed RPM, checked, repackaged as NAME at
# VERSION-RELEASE with the original's provides (but a sysusers user or group) and only the PATHs, byte for byte
# (no strip, no build-id links). Its requirements are generated from those files (none with STANDIN_NO_AUTOREQ).
standin() {
  local name=$1 ver=$2 rel=$3 summary=$4 rpmf=$5; shift 5
  local d; d=$(mktemp -d); mkdir -p "$d/files"
  rpm -K "$rpmf" >> "$O/tools.log"
  # Not a pipe: cpio stops reading at the archive trailer, and under pipefail rpm2cpio's padding write after
  # it can die of SIGPIPE (exit 141).
  rpm2cpio "$rpmf" > "$d/payload.cpio"
  (cd "$d/files" && cpio -idm --quiet < "$d/payload.cpio")
  rm -f "$d/payload.cpio"
  local keep=$d/keep; : > "$keep"
  for p in "$@"; do
    [ -e "$d/files$p" ] || [ -L "$d/files$p" ] || { echo "stand-in $name: $p is not in $(basename "$rpmf")"; exit 4; }
    echo "$p" >> "$keep"
  done
  {
    printf 'Name: %s\nVersion: %s\nRelease: %s\nSummary: %s\nLicense: %s\n' "$name" "$ver" "$rel" "$summary" \
      "$(rpm -qp --qf '%{LICENSE}' "$rpmf")"
    [ -z "${STANDIN_NO_AUTOREQ:-}" ] || echo 'AutoReq: no'
    rpm -qp --provides "$rpmf" | grep -v -E "^$name(\\(|\\s|$)" |
      grep -v -E '^(user|group)\(' | sed 's/^/Provides: /' || true
    cat <<SPEC
%global __os_install_post %{nil}
%global debug_package %{nil}
%global _build_id_links none
%description
Fedora's $(basename "$rpmf"), checked; the Mod ships only the files listed.
%install
mkdir -p %{buildroot}
while read -r p; do mkdir -p "%{buildroot}\$(dirname "\$p")"; cp -a "$d/files\$p" "%{buildroot}\$p"; done < $keep
%files
SPEC
    sed 's/^/"/; s/$/"/' "$keep"
  } > "$d/$name.spec"
  rpmbuild -bb --define "_topdir $d/top" --define "dist %{nil}" "$d/$name.spec" >> "$O/tools.log" 2>&1
  ls "$d"/top/RPMS/*/"$name"-*.rpm
}

# Fedora's ibus requires ibus-panel (and ibus-xinit) at its own EVR whenever one of several desktops is installed
# (rich dependencies). When the Mod's transaction meets one, until the base's ibus build ships it, the Mod
# carries Fedora's signed files of that subpackage at the base's ibus EVR (ibus-xinit's are /etc/X11 files, which
# the layer leaves out like all of /etc).
for sub in ibus-panel ibus-xinit; do
  if rpm --root "$R" -q --quiet ibus && ! rpm --root "$R" -q --quiet "$sub" &&
     ! "${dnf[@]}" --setopt=best=False "${lock[@]}" --assumeno install $want > "$O/transaction-$sub-probe.txt" 2>&1 &&
     grep -q "$sub" "$O/transaction-$sub-probe.txt"; then
    iver=$(rpm --root "$R" -q --qf '%{VERSION}' ibus); irel=$(rpm --root "$R" -q --qf '%{RELEASE}' ibus)
    I=$(mktemp -d); dnf5 -q download --destdir="$I" "$sub-$iver" --setopt=cachedir="$W/cache" >> "$O/tools.log"
    ipkg=$(STANDIN_NO_AUTOREQ=1 standin "$sub" "$iver" "$irel" "Fedora $sub at the base's ibus EVR" "$(ls "$I"/"$sub"-[0-9]*.rpm)" \
      $(rpm -qpl "$I"/"$sub"-[0-9]*.rpm | grep -v '^/usr/lib/\.build-id'))
    rpm --root "$R" -i --nodeps --noscripts "$ipkg"
    echo "$sub $iver-$irel (Fedora files at the base's ibus EVR)" >> "$O/stand-ins.txt"
  fi
done

# LUMA_BUILDS: Luma's build of a Fedora package (a patch the Mod needs), exactly the repository-only pin for
# this CPU, from /w/luma-rpms (build.sh --luma-rpms).
declare -A luma_rpm=()
for name in "${LUMA_BUILDS[@]}"; do
  nevra=$(grep -E "^$name-[^-]+-[^-]+\.(x86_64|aarch64|noarch)$" "$SRC/config/desktop/repository-packages.txt" |
    sed -E "s/\.(x86_64|aarch64)$/.$(uname -m)/") || true
  [ "$(printf '%s\n' "$nevra" | grep -c .)" = 1 ] || { echo "LUMA_BUILDS: no single repository-only pin for $name"; exit 4; }
  # A pin carries the package's epoch (NAME-E:V-R.A); the pipeline's pool names the file after the pin,
  # rpmbuild's output after NAME-V-R.A.
  rpmf=/w/luma-rpms/$nevra.rpm
  [ -f "$rpmf" ] || rpmf=/w/luma-rpms/$(printf '%s' "$nevra" | sed -E 's/-[0-9]+:/-/').rpm
  [ -f "$rpmf" ] || { echo "LUMA_BUILDS: $nevra.rpm is not in --luma-rpms"; exit 4; }
  [ "$(rpm -qp --qf '%{NAME}-%|EPOCH?{%{EPOCH}:}:{}|%{VERSION}-%{RELEASE}.%{ARCH}' "$rpmf")" = "$nevra" ] ||
    { echo "LUMA_BUILDS: $rpmf is not $nevra"; exit 4; }
  rpm -K "$rpmf" >> "$O/tools.log"
  luma_rpm[$name]=$rpmf
  echo "$nevra $(sha256sum "$rpmf" | cut -d' ' -f1)" >> "$O/luma-builds.txt"
done

# split.txt: Fedora's package (or Luma's build, LUMA_BUILDS), checked, stands in at its own EVR (release
# .luma.split) with only the listed paths.
local_rpms=()
if [ -f "$CONF/split.txt" ]; then
  while read -r name paths; do
    case $name in ''|'#'*) continue ;; esac
    if [ -n "${luma_rpm[$name]:-}" ]; then
      rpmf=${luma_rpm[$name]}; unset "luma_rpm[$name]"
    else
      I=$(mktemp -d)
      "${dnf[@]}" -q "${lock[@]}" download --destdir="$I" "$name" >> "$O/tools.log"
      rpmf=$(ls "$I"/"$name"-[0-9]*.rpm)
    fi
    v=$(rpm -qp --qf '%{VERSION}' "$rpmf"); r=$(rpm -qp --qf '%{RELEASE}' "$rpmf")
    # shellcheck disable=SC2086
    s=$(standin "$name" "$v" "$r.luma.split" "Fedora $name $v-$r, part" "$rpmf" $paths); local_rpms+=("$s")
    echo "$name $v-$r: ${paths:-(no files)}" >> "$O/stand-ins.txt"
  done < "$CONF/split.txt"
fi
# LUMA_BUILDS not split: installed whole.
for name in "${!luma_rpm[@]}"; do local_rpms+=("${luma_rpm[$name]}"); done

if ! "${dnf[@]}" -y --setopt=best=False --setopt=keepcache=True "${lock[@]}" install $want "${local_rpms[@]}" \
    > "$O/transaction.txt" 2>&1; then
  cat "$O/transaction.txt"
  # The desktop needs a newer build of some base package. The unfixed solver names the candidates; one is
  # needed when the desktop does not resolve with it alone fixed at the base build. List those (an update for
  # the base) and ship nothing.
  "${dnf[@]}" --assumeno install $want "${local_rpms[@]}" > "$O/transaction-unlocked.txt" 2>&1 || true
  awk '/^Upgrading:/{f=1;next} /^[A-Z][a-z]+( [a-z]+)*:/{f=0}
       f && /^ [a-z0-9]/{p=$1; v=$3} f && /^ +replacing /{print p, $4, v}' "$O/transaction-unlocked.txt" > "$O/candidates.txt"
  echo "# package base-build needed-build: $MOD_NAME needs a newer build than the base has (update the base)" \
    > "$O/base-updates-needed.txt"
  while read -r name have need; do
    mapfile -t only < <(awk 'NR == FNR {free[$1] = 1; next} !($1 in free) {print "--exclude=" $2}' \
      <(awk -v n="$name" '$1 != n {print $1}' "$O/candidates.txt") "$O/base-lock.txt")
    "${dnf[@]}" --setopt=best=False "${only[@]}" --assumeno install $want "${local_rpms[@]}" > "$O/only-$name.txt" 2>&1 || true
    grep -q '^Transaction Summary:' "$O/only-$name.txt" && continue
    echo "$name $have $need"
    grep -E '^ *- ' "$O/only-$name.txt" | grep -v 'filtered out by exclude' | sed 's/^ *- /  why: /' | sort -u
  done < "$O/candidates.txt" >> "$O/base-updates-needed.txt"
  cat "$O/base-updates-needed.txt"
  echo "REFUSED: $MOD_NAME needs base updates (base-updates-needed.txt)"; exit 7
fi
cat "$O/transaction.txt"
# The transaction may only add packages.
if grep -E '^ *(Upgrading|Downgrading|Reinstalling|Removing|Replacing):' "$O/transaction.txt"; then
  echo "REFUSED: base package changed"; exit 3; fi
rpm --root "$R" -qa --qf '%{NAME}\n' | sort | comm -13 "$O/base-names.txt" - > "$O/added-packages.txt"
for e in "${EXCLUDE[@]}"; do
  ! grep -qx "$e" "$O/added-packages.txt" || { echo "REFUSED: $e is excluded (desktop-mod.conf)"; exit 5; }; done
for g in "${REFUSE_PATHS[@]}"; do
  ! find "$R/usr" -path "$R$g" | grep . || { echo "REFUSED: $g (desktop-mod.conf REFUSE_PATHS)"; exit 5; }; done
[ ! -d "$R/usr/lib/sysusers.d" ] || ls "$R/usr/lib/sysusers.d/" > "$O/sysusers.txt"
# Which package build ships each path: two Mods may ship one path only as the same file of the same build.
# The paths the build moves (PAM services, user units' wants links) keep the package of the path they came from.
rpm --root "$R" -qa --qf '[%{FILENAMES}\t%{=NEVRA}\n]' > "$W/rpm-files.txt"
{ grep '^/usr/' "$W/rpm-files.txt" || true; sed -n 's|^/etc/pam\.d/|/usr/lib/pam.d/|p' "$W/rpm-files.txt"; } | sort -u > "$O/file-owners.txt"
rm -f "$W/rpm-files.txt"

# The tree: /usr only, without DROP_PATHS.
mkdir -p "$P"; cp -a "$R/usr" "$P/"; rm -rf "$P/usr/lib/sysimage"
: > "$O/paths-dropped.txt"
for d in "${DROP_PATHS[@]}"; do
  [ -e "$P$d" ] || { echo "DROP_PATHS: $d is not in the tree"; exit 4; }
  rm -rf "${P:?}$d"; echo "$d" >> "$O/paths-dropped.txt"; done
# MIME and GSettings data: the inputs only (package and schema XML, at their usual places). The base's
# compiled caches are Luma's; the Mod ships no regenerated copy (scripts/mods/check-layer.py refuses one).
{ find "$P/usr/share/mime" -mindepth 1 ! -path "$P/usr/share/mime/packages" ! -path "$P/usr/share/mime/packages/*.xml" || true
  find "$P/usr/share/glib-2.0/schemas" -mindepth 1 ! -name '*.xml' ! -name '*.override' || true; } 2>/dev/null |
  sort -r | tee "$O/caches-dropped.txt" | while read -r f; do rm -rf "$f"; done
{ ls "$P/usr/share/mime/packages" 2>/dev/null | sed 's/^/mime: /' || true
  ls "$P/usr/share/glib-2.0/schemas" 2>/dev/null | sed 's/^/schema: /' || true; } > "$O/cache-inputs.txt"
# /etc: xdg defaults -> the Mod's config dir (read by its session through the wrapper); PAM services (lock
# screens) -> the vendor dir PAM also reads; anything else is dropped and listed.
if [ -d "$R/etc/xdg" ] && [ -n "$(ls -A "$R/etc/xdg")" ]; then
  [ -n "$SESSION_WRAPPER" ] || { echo "REFUSED: /etc/xdg defaults but no SESSION_WRAPPER to read them"; ls -R "$R/etc/xdg"; exit 4; }
  mkdir -p "$P$MOD/xdg"; cp -a "$R/etc/xdg/." "$P$MOD/xdg/"
fi
[ -d "$R/etc/pam.d" ] && { mkdir -p "$P/usr/lib/pam.d"; cp -a "$R/etc/pam.d/." "$P/usr/lib/pam.d/"; }
: > "$O/etc-dropped.txt"
[ ! -d "$R/etc" ] || (cd "$R/etc" && find . -mindepth 1 \( -path ./xdg -o -path './xdg/*' -o -path ./pam.d -o -path './pam.d/*' \) -prune -o -print | sort) > "$O/etc-dropped.txt"

# Units the packages enable on targets every session or the system reaches (default.target.wants ...) would
# run in Prairie too: user units move to SESSION_TARGET (the Mod's sessions only); anything else refuses.
U=$P/usr/lib/systemd/user
for link in "$U"/default.target.wants/* "$U"/graphical-session.target.wants/*; do
  [ -L "$link" ] || continue
  mkdir -p "$U/$SESSION_TARGET.wants"; mv "$link" "$U/$SESSION_TARGET.wants/"
  owner=$(awk -F '\t' -v from="${link#"$P"}" -v to="/usr/lib/systemd/user/$SESSION_TARGET.wants/${link##*/}" \
    '$1 == from {print to "\t" $2}' "$O/file-owners.txt")
  [ -z "$owner" ] || printf '%s\n' "$owner" >> "$O/file-owners.txt"
  rmdir --ignore-fail-on-non-empty "${link%/*}"; echo "user unit ${link##*/}: $SESSION_TARGET" >> "$O/units-moved.txt"
done
if find "$P/usr/lib/systemd" -path '*.wants/*' -o -path '*.requires/*' | grep -v -E "/systemd/user/$SESSION_TARGETS_RE\\.wants/"; then
  echo "REFUSED: units enabled outside the Mod's own session targets"; exit 8; fi

# The Mod's own files (config/mods/MOD_NAME/layer/sysext), then its build hook.
cp -r --no-preserve=mode,ownership,xattr --preserve=timestamps,links "$CONF/layer/sysext/." "$P/"
# Modes as git records them (0644, or 0755 for programs and directories), whatever the checkout's umask, and
# none of the checkout's ACLs or other extended attributes.
(cd "$CONF/layer/sysext" && find . -mindepth 1) | while read -r f; do
  if [ -d "$P/$f" ] || [ -x "$CONF/layer/sysext/$f" ]; then chmod 0755 "$P/$f"; else chmod 0644 "$P/$f"; fi
done
[ ! -f "$CONF/build-hook.sh" ] || . "$CONF/build-hook.sh"
# Session files: the Mod's, through its wrapper when it has one, and through session-bound
# (scripts/mods/desktop/session): however the session ends, its session-end watcher stops what the desktop
# started in the person's user manager, listed in $MOD/session-units ("unit" lines: the Mod's user services;
# "bus" lines: its session D-Bus services, whose bus-activated units nothing else stops).
L=$P/usr/libexec/luma-mod-$MOD_NAME
mkdir -p "$L"
install -m 0755 "$SRC/scripts/mods/desktop/session/session-bound" "$SRC/scripts/mods/desktop/session/session-end" "$L/"
n=0
for f in "$P"/usr/share/wayland-sessions/*.desktop "$P"/usr/share/xsessions/*.desktop; do
  [ -f "$f" ] && grep -q "^Exec=.*$SESSION_EXEC" "$f" || continue
  [ -z "$SESSION_WRAPPER" ] || sed -i "s|^Exec=|Exec=/usr/libexec/luma-mod-$MOD_NAME/$SESSION_WRAPPER |" "$f"
  sed -i "s|^Exec=|Exec=/usr/libexec/luma-mod-$MOD_NAME/session-bound |" "$f"
  n=$((n + 1))
done
[ "$n" -gt 0 ] || { echo "no $DESKTOP session file"; exit 4; }
mkdir -p "$P$MOD"
{ find "$P/usr/lib/systemd/user" -maxdepth 1 \( -type f -o -type l \) -name '*.service' ! -name '*@.service' \
    -printf 'unit %f\n' 2>/dev/null || true
  { cat "$P"/usr/share/dbus-1/services/*.service 2>/dev/null || true; } | sed -n 's/^Name=\(.*\)/bus \1/p'; } | sort -u > "$P$MOD/session-units"
cp "$P$MOD/session-units" "$O/session-units.txt"
# session_scoped_settings (manifest.json), checked by engine-manifest.py: the session wrapper reads them here.
python3 -I - "$SRC/scripts/mods/desktop/engine-manifest.py" "$CONF" > "$O/session-scoped-settings.txt" <<'PY'
import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("engine_manifest", sys.argv[1])
module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
conf = Path(sys.argv[2])
declared = json.loads((conf / "manifest.json").read_text()) if (conf / "manifest.json").is_file() else {}
sys.stdout.write("".join(path + "\n" for path in module.scoped_settings(declared, conf)))
PY
[ ! -s "$O/session-scoped-settings.txt" ] || install -m 0644 "$O/session-scoped-settings.txt" "$P$MOD/session-scoped-settings"
# Nothing of the Mod may act outside its own sessions: autostart, user units, session D-Bus names, other
# shells' session files (check-session-scope.py).
allow=(); for a in "${SESSION_CHECK_ALLOW[@]}"; do allow+=(--allow "$a"); done
python3 -I "$SRC/scripts/mods/desktop/check-session-scope.py" "$P" --mod "$MOD_NAME" --desktop "$DESKTOP" \
  --targets-re "$SESSION_TARGETS_RE" --session-exec "$SESSION_EXEC" ${allow[@]+"${allow[@]}"} \
  | tee "$O/session-scope.txt" || exit 10


unset SYSEXT_LEVEL; . "$B/os-release"
mkdir -p "$P/usr/lib/extension-release.d"
printf 'ID=%s\nVERSION_ID=%s\nSYSEXT_SCOPE=system\nSYSEXT_ID=%s\n' "$ID" "$VERSION_ID" "$MOD_NAME" \
  > "$P/usr/lib/extension-release.d/extension-release.$MOD_NAME"
# The OS build's SYSEXT_LEVEL (scripts/os/lib/release_identity.py): systemd-sysext merges the layer on exactly
# the OS build it was made for, so an OS update holds it until the build for the new OS is fetched.
[ -z "${SYSEXT_LEVEL:-}" ] || printf 'SYSEXT_LEVEL=%s\n' "$SYSEXT_LEVEL" >> "$P/usr/lib/extension-release.d/extension-release.$MOD_NAME"

# Directory metadata of the layer wins over the base's while merged: no build-host group, no setgid, and
# every directory the base has keeps the base's mode and owner. Refuse whatever still would change the base.
G=$(stat -c %g "$W")
[ "$G" = 0 ] || find "$P" -group "$G" -exec chgrp -h 0 {} +
find "$P" -type d -perm -2000 -exec chmod g-s {} +
python3 -I "$SRC/scripts/mods/check-layer.py" "$P" --base "$B/usr.txt" \
  $([ ! -f "$CONF/manifest.json" ] || echo --manifest "$CONF/manifest.json") $([ "$G" = 0 ] || echo --build-group "$G")

(cd "$P" && find . -mindepth 1 | sort) > "$O/files-sysext.txt"
mkfs.erofs --quiet -zlz4hc -T0 --file-contexts="$B/selinux/file_contexts" "$O/$MOD_NAME.raw" "$P"
# The image as the Mods engine and Depot read it, with their own guard (luma_mods/layer_guard.py) against the
# base: directory metadata, special modes and file capabilities the manifest declares, ACLs, overlay markers.
if ! python3 -I "$SRC/scripts/mods/check-layer.py" --image "$O/$MOD_NAME.raw" --base "$B/usr.txt" \
    $([ ! -f "$CONF/manifest.json" ] || echo --manifest "$CONF/manifest.json") > "$O/layer-guard.txt" 2>&1; then
  cat "$O/layer-guard.txt"; echo "REFUSED: the Mods layer guard refuses $MOD_NAME.raw"; rm -f "$O/$MOD_NAME.raw"; exit 9
fi
echo "layer guard: $(grep -c . "$O/layer-guard.txt") problems in $MOD_NAME.raw"
(cd "$O" && sha256sum "$MOD_NAME.raw" > "$MOD_NAME.raw.sha256")
# The engine's record of the Mod (identity from manifest.json, file list, units, D-Bus services, sessions),
# delivered with the image to /var/lib/luma/mods/available/MOD_NAME.{raw,json}.
python3 -I "$SRC/scripts/mods/desktop/engine-manifest.py" "$MOD_NAME" --tree "$P" --image "$O/$MOD_NAME.raw" \
  --config "$CONF" --base "$B" --presentations "${PRESENTATIONS[*]}" --owners "$O/file-owners.txt" \
  --out "$O/$MOD_NAME.json"
find "$P/usr/share/wayland-sessions" "$P/usr/share/xsessions" -name '*.desktop' -exec grep -h '^Exec=' {} + 2>/dev/null || true
echo "$(wc -l < "$O/added-packages.txt") packages, $(wc -l < "$O/files-sysext.txt") paths, $(du -sm --apparent-size "$P" | cut -f1) MiB tree"
ls -l "$O/$MOD_NAME.raw"; cat "$O/$MOD_NAME.raw.sha256"
