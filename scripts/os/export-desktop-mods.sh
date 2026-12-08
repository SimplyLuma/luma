#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Desktop Mods for a candidate (ADR-064): build each desktop Mod against the
# exported candidate commit and add it, signed, to the candidate repository
# beside the OS ref, so publish-channel.sh publishes it with the OS.
#
#   export-desktop-mods.sh --build-id YYYYMMDD.N [--stage base|build|commit|all]
#                          [--mods NAME,...] [--work DIR]
#
# Runs after export-ostree.sh (needs export.env) and before the gate, so the
# gate can test the very layers that publish. Stages:
#   base    read the candidate's os-release, rpm database, file contexts and
#           /usr listing for each Mod (scripts/mods/desktop/build.sh --base-only);
#           cheap, on the host with the candidate repository;
#   build   build each Mod (rootful podman, ~5-20 min each) on a host of the
#           candidate's CPU; for aarch64 copy WORK to the ARM builder, run
#           `--stage build` there with the same --work, and copy WORK/<mod>/out back;
#   commit  one commit per Mod on luma/mods/<major>/<arch>/<mod>/<channel>,
#           holding <mod>.raw and <mod>.json, parent = the published head of
#           that ref, signed with the OS release key; listed in
#           builds/<id>/desktop-mods.env ("ref commit" lines), which
#           publish-channel.sh publishes with the OS ref.
# A Mod that fails to build is left out (logged); the OS still publishes and
# the Mods app says that desktop has no download for this version yet.
#
# The layer's record names the candidate commit it was built for, and its
# extension-release the candidate's SYSEXT_LEVEL, so a device merges it only
# on that OS build (src/luma-mods/luma_mods/mod_refs.py).

set -euo pipefail
. "$(dirname -- "$0")/lib/common.sh"

build_id= stage=all mods_arg= work=
while [ "$#" -gt 0 ]; do
  case "$1" in
    --build-id) build_id=${2:?}; shift 2 ;;
    --stage) stage=${2:?}; shift 2 ;;
    --mods) mods_arg=${2:?}; shift 2 ;;
    --work) work=${2:?}; shift 2 ;;
    *) printf 'usage: %s --build-id ID [--stage base|build|commit|all] [--mods NAME,...] [--work DIR]\n' "$0" >&2
       exit 2 ;;
  esac
done
[[ "$build_id" =~ ^[0-9]{8}\.[0-9]+$ ]] || luma_os_die 'invalid build id'
case "$stage" in base|build|commit|all) ;; *) luma_os_die "unknown stage: $stage" ;; esac

luma_os_require_root
luma_os_require_tools ostree python3 flock
build_dir="$LUMA_OS_ROOT/builds/$build_id"
[ -s "$build_dir/export.env" ] || luma_os_die "build has no exported candidate: $build_dir"
luma_os_load_build_env "$build_dir/build.env"
luma_os_load_env "$build_dir/export.env"
candidate=$LUMA_EXPORT_CANDIDATE
candidate_repo="$LUMA_OS_ROOT/ostree/candidate-repo"
channel=$LUMA_OS_CHANNEL
published_repo=$(luma_os_channel_repo "$channel")
work=${work:-$LUMA_OS_ROOT/tmp/desktop-mods/$build_id}
log="$build_dir/logs/desktop-mods.log"
install -d -m 0755 "$work" "$build_dir/logs"

mods=()
if [ -n "$mods_arg" ]; then
  IFS=',' read -r -a mods <<<"$mods_arg"
else
  for conf in "$luma_os_repo_root"/config/mods/*/desktop-mod.conf; do
    [ -f "$conf" ] && mods+=("$(basename -- "$(dirname -- "$conf")")")
  done
fi
[ "${#mods[@]}" -gt 0 ] || { luma_os_log 'no desktop Mods in the source'; exit 0; }
for mod in "${mods[@]}"; do
  [ -f "$luma_os_repo_root/config/mods/$mod/desktop-mod.conf" ] || luma_os_die "not a desktop Mod: $mod"
done
build_sh="$luma_os_repo_root/scripts/mods/desktop/build.sh"

if [ "$stage" = base ] || [ "$stage" = all ]; then
  for mod in "${mods[@]}"; do
    "$build_sh" "$mod" --repo "$candidate_repo" --ref "$candidate" --work "$work/$mod" --base-only >>"$log" 2>&1 ||
      luma_os_die "could not read the candidate for $mod (see $log)"
  done
  luma_os_log "desktop Mods: base of $candidate taken for ${mods[*]}"
fi

if [ "$stage" = build ] || [ "$stage" = all ]; then
  [ "$(uname -m)" = "$LUMA_OS_ARCH" ] ||
    luma_os_die "build $LUMA_OS_ARCH desktop Mods on a $LUMA_OS_ARCH host (this is $(uname -m)); see --stage"
  # Luma's builds the Mods take instead of Fedora's: the build's repository-only pins.
  rpms="$work/luma-rpms"
  rm -rf "$rpms"; install -d -m 0755 "$rpms"
  if [ -s "$build_dir/repository-packages.manifest" ]; then
    while read -r nevra _; do
      [ -n "$nevra" ] || continue
      ln "$build_dir/packages/Packages/$nevra.rpm" "$rpms/" 2>/dev/null ||
        cp "$build_dir/packages/Packages/$nevra.rpm" "$rpms/"
    done <"$build_dir/repository-packages.manifest"
  fi
  for mod in "${mods[@]}"; do
    [ "$(cut -d' ' -f1 "$work/$mod/base/commit" 2>/dev/null)" = "$candidate" ] ||
      luma_os_die "$mod: no base of $candidate in $work/$mod (run --stage base first)"
    started=$SECONDS
    if "$build_sh" "$mod" --work "$work/$mod" --luma-rpms "$rpms" >"$work/$mod.build.log" 2>&1; then
      luma_os_log "desktop Mod $mod built ($((SECONDS - started)) s, $(stat -c %s "$work/$mod/out/$mod.raw") bytes)"
    else
      rm -f "$work/$mod/out/$mod.raw" "$work/$mod/out/$mod.json"
      luma_os_log "desktop Mod $mod did not build; left out (see $work/$mod.build.log)"
    fi
  done
fi

[ "$stage" = commit ] || [ "$stage" = all ] || exit 0

luma_os_require_tools gpg
install -d -m 0700 "$LUMA_OS_ROOT/locks"
exec 8>"$LUMA_OS_ROOT/locks/candidate-repo.lock"
flock -w 3600 8 || luma_os_die 'candidate repository is locked by another job'
list="$build_dir/desktop-mods.env"
: >"$list.new"
luma_os_gpg_unlock
trap luma_os_gpg_lock EXIT
for mod in "${mods[@]}"; do
  out="$work/$mod/out"
  if [ ! -s "$out/$mod.raw" ] || [ ! -s "$out/$mod.json" ]; then
    luma_os_log "desktop Mod $mod: nothing built; left out"
    continue
  fi
  python3 - "$out/$mod.json" "$out/$mod.raw" "$mod" "$candidate" <<'PY' || luma_os_die "$mod: the build is not for this candidate"
import hashlib, json, sys
record, image, mod, candidate = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3], sys.argv[4]
digest = hashlib.sha256(open(image, 'rb').read()).hexdigest()
problems = [problem for problem, bad in (
    ('name', record.get('name') != mod), ('kind', record.get('kind') != 'desktop'),
    ('sha256', record['layers']['sysext'].get('sha256') != digest),
    ('built_for', record.get('built_for', {}).get('commit') != candidate)) if bad]
sys.exit(f'{mod}: {", ".join(problems)}' if problems else 0)
PY
  mod_ref="luma/mods/$LUMA_OS_MAJOR/$LUMA_OS_ARCH/$mod/$channel"
  tree="$work/$mod/tree"
  rm -rf "$tree"; install -d -m 0755 "$tree"
  install -m 0644 "$out/$mod.raw" "$out/$mod.json" "$tree/"
  # The ref's history is the builds for earlier OS commits: a device that has
  # not updated yet still finds the build for its own commit. The ref moves only
  # once the commit is signed (luma_os_mod_data_sign), hence --orphan.
  parent_args=() parent=
  if [ -f "$published_repo/config" ]; then
    parent=$(ostree rev-parse --repo="$published_repo" "$mod_ref" 2>/dev/null || true)
  fi
  if [ -n "$parent" ]; then
    ostree pull-local --repo="$candidate_repo" --untrusted --commit-metadata-only "$published_repo" "$parent" >/dev/null
    parent_args=(--parent="$parent")
  fi
  size=$(stat -c %s "$out/$mod.raw")
  title=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["title"])' "$out/$mod.json")
  commit=$(ostree commit --repo="$candidate_repo" --orphan --tree=dir="$tree" --owner-uid=0 --owner-gid=0 \
    --subject="$title for $LUMA_OS_VERSION" --body= "${parent_args[@]}" \
    --add-metadata-string=org.projectluma.mod.name="$mod" \
    --add-metadata-string=org.projectluma.mod.kind=desktop \
    --add-metadata-string=org.projectluma.mod.os-commit="$candidate" \
    --add-metadata-string=org.projectluma.mod.os-version="$LUMA_OS_VERSION" \
    --add-metadata-string=org.projectluma.mod.image-version="$LUMA_BUILD_ID" \
    --add-metadata-string=org.projectluma.mod.layer-sha256="$(luma_os_sha256 "$out/$mod.raw")" \
    --add-metadata-string=org.projectluma.mod.layer-size="$size" \
    --add-metadata="ostree.ref-binding=['$mod_ref']" \
    --add-metadata-string=ostree.collection-binding="$LUMA_OS_COLLECTION_ID")
  [[ "$commit" =~ ^[0-9a-f]{64}$ ]] || luma_os_die "$mod: commit failed"
  printf '%s %s\n' "$mod_ref" "$commit" >>"$list.new"
  luma_os_log "desktop Mod $mod: $commit on $mod_ref ($size bytes, parent ${parent:-none})"
done
luma_os_mod_data_sign "$candidate_repo" "$list.new"
ostree summary --repo="$candidate_repo" --update \
  --gpg-sign="$(luma_os_gpg_fingerprint)" --gpg-homedir="$(luma_os_gpg_home)"
luma_os_gpg_lock
trap - EXIT
mv "$list.new" "$list"
luma_os_log "desktop Mods for $candidate: $(wc -l <"$list") signed ($list)"
