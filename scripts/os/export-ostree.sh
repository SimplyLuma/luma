#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Turn a built image into a signed candidate commit for its channel.
#
#   export-ostree.sh --build-id YYYYMMDD.N
#
# 1. The image's OCI layout is imported with OSTree's container tooling (run
#    from the image itself, so the importer matches the tree) into a
#    private bare-user staging repository. The importer writes one merged commit whose
#    tree carries the image's SELinux labels and the /usr/etc layout rpm-ostree
#    deploys.
# 2. A candidate commit is written into the private candidate archive
#    repository, restoring metadata lost by user-mode checkout from the pinned
#    image and preserving its imported policy labels, bound to the channel ref and collection,
#    whose parent is the channel's current published head, with the build's
#    version and provenance metadata and the rpm package list rpm-ostree uses
#    for `db diff` and update previews.
# 3. The candidate commit is signed with the Luma OS Release key and the
#    candidate repository's ref and signed summary are updated so the VM gate
#    can install and update from it exactly as a device would.
#
# The channel's published repository must be present: a working root whose
# published repository is missing (an unmounted bind, say) would otherwise
# export a candidate with no parent. A channel's first release sets
# LUMA_EXPORT_FIRST_RELEASE=1.
#
# Nothing here touches a published repository. A candidate that fails its gate
# is deleted from the candidate repository by scripts/os/discard-candidate.sh.

set -euo pipefail
. "$(dirname -- "$0")/lib/common.sh"

build_id=
prepare_only=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --build-id) build_id=${2:?}; shift 2 ;;
    --prepare-only) prepare_only=1; shift ;;
    *) printf 'usage: %s --build-id YYYYMMDD.N [--prepare-only]\n' "$0" >&2; exit 2 ;;
  esac
done
[[ "$build_id" =~ ^[0-9]{8}\.[0-9]+$ ]] || luma_os_die 'invalid build id'

luma_os_require_root
luma_os_require_tools ostree python3 flock
if [ "$prepare_only" = 0 ]; then luma_os_require_tools gpg; fi
luma_os_check_host
luma_os_check_space 20

build_dir="$LUMA_OS_ROOT/builds/$build_id"
[ -s "$build_dir/build.env" ] || luma_os_die "build is not complete: $build_dir"
luma_os_load_build_env "$build_dir/build.env"
channel=$LUMA_OS_CHANNEL
ref=$(luma_os_channel_ref "$channel")
if [ ! -d "$build_dir/oci" ]; then
  # Retention removes the layout once a build is exported; re-export (resume)
  # recreates it from the build's image, whose id the build recorded.
  luma_os_podman image exists "$LUMA_IMAGE_TAG" ||
    luma_os_die "build has neither an OCI layout nor its image: $LUMA_IMAGE_TAG"
  [ "$(luma_os_podman image inspect --format '{{.Id}}' "$LUMA_IMAGE_TAG")" = "$LUMA_IMAGE_ID" ] ||
    luma_os_die "image $LUMA_IMAGE_TAG is not the image this build recorded"
  luma_os_podman push --quiet --format oci "$LUMA_IMAGE_TAG" "oci:$build_dir/oci:luma" >>"$build_dir/logs/export.log" 2>&1
fi
log="$build_dir/logs/export.log"

install -d -m 0700 "$LUMA_OS_ROOT/locks"
exec 8>"$LUMA_OS_ROOT/locks/candidate-repo.lock"
flock -w 3600 8 || luma_os_die 'candidate repository is locked by another job'

import_repo="$LUMA_OS_ROOT/ostree/import"
candidate_repo="$LUMA_OS_ROOT/ostree/candidate-repo"
published_repo=$(luma_os_channel_repo "$channel")
install -d -m 0700 "$LUMA_OS_ROOT/ostree"
# Refuse shared/inherited staging metadata before an importer can cache it; a
# refused cache is moved aside unread and replaced by a fresh one.
python3 "$luma_os_repo_root/scripts/os/lib/private_import_repo.py" --quarantine-refused "$import_repo"
[ -f "$import_repo/config" ] || ostree init --repo="$import_repo" --mode=bare-user
[ "$(ostree config --repo="$import_repo" get core.mode)" = bare-user ] ||\
  luma_os_die 'import cache has the wrong repository mode; quarantine it and use a fresh private path'
if [ ! -f "$candidate_repo/config" ]; then
  ostree init --repo="$candidate_repo" --mode=archive --collection-id="$LUMA_OS_COLLECTION_ID"
fi
[ "$(ostree config --repo="$candidate_repo" get core.collection-id)" = "$LUMA_OS_COLLECTION_ID" ] ||
  luma_os_die 'candidate repository has the wrong collection id'

luma_os_log "importing $LUMA_IMAGE_TAG into OSTree"
# Container-side paths: /mnt in a bootable image is a link into /var.
image_ref="ostree-unverified-image:oci:/run/luma-import/oci:luma"
luma_os_podman run --rm --net=none --privileged --security-opt label=disable \
  --volume "$build_dir/oci:/run/luma-import/oci:ro" \
  --volume "$import_repo:/run/luma-import/repo" \
  --entrypoint /usr/bin/ostree \
  "$LUMA_IMAGE_TAG" container image pull /run/luma-import/repo "$image_ref" >"$build_dir/logs/import.out" 2>"$build_dir/logs/import.err" || {
  cat "$build_dir/logs/import.err" "$build_dir/logs/import.out" >>"$log"
  luma_os_die "container import failed; log: $build_dir/logs/import.err"
}
cat "$build_dir/logs/import.err" "$build_dir/logs/import.out" >>"$log"
# The importer reports "Wrote: <image> => <merged commit>" (or "No changes in
# <image> => <merged commit>" when the same image was imported before) on
# stdout. Its warnings go to stderr, unterminated while it writes them: in one
# file they can land in front of that line and hide the commit.
merge=$(sed -n -E 's/^(Wrote:|No changes in) .* => ([0-9a-f]{64})$/\2/p' "$build_dir/logs/import.out" | tail -n 1)
[[ "$merge" =~ ^[0-9a-f]{64}$ ]] || luma_os_die "the importer reported no merged commit; log: $build_dir/logs/import.out"
ostree show --repo="$import_repo" "$merge" >/dev/null || luma_os_die "imported commit $merge is not in $import_repo"
luma_os_log "imported tree commit $merge"

# The tree must carry the rpm database and a kernel with its initramfs.
ostree ls --repo="$import_repo" "$merge" /usr/share/rpm/rpmdb.sqlite >/dev/null ||
  luma_os_die 'imported tree has no rpm database'
kver=$(luma_os_podman run --rm --net=none --security-opt label=disable "$LUMA_IMAGE_TAG" \
  ls /usr/lib/modules | head -n 1)
ostree ls --repo="$import_repo" "$merge" "/usr/lib/modules/$kver/vmlinuz" "/usr/lib/modules/$kver/initramfs.img" >/dev/null ||
  luma_os_die "imported tree has no bootable kernel for $kver"
ostree ls --repo="$import_repo" "$merge" /usr/etc/os-release >/dev/null 2>&1 ||
  ostree ls --repo="$import_repo" "$merge" /usr/etc/ostree/remotes.d/luma.conf >/dev/null ||
  luma_os_die 'imported tree does not carry /usr/etc'

# Capture the mounted image once, without container runtime mounts. Directory,
# symlink and forced-copy file metadata comes from this image; SELinux labels
# stay exactly as computed by the importer using the image's own policy.
modes="$build_dir/image-modes.txt"
directory_manifest="$build_dir/image-import-metadata.json"
directory_tar="$build_dir/metadata-repair.tar"
image_root=$(luma_os_podman image mount "$LUMA_IMAGE_ID")
image_mount_owned=1
release_image_mount() {
  [ "$image_mount_owned" = 1 ] || return 0
  luma_os_podman image unmount "$LUMA_IMAGE_ID" >/dev/null
  image_mount_owned=0
}
trap release_image_mount EXIT
trap 'exit 143' HUP INT TERM
private_metadata_args=()
if [ -n "${LUMA_OS_PRIVATE_RPM_PERMISSION_POLICY:-}" ]; then
  [ "$LUMA_SOURCE_DIRTY" = true ] || luma_os_die 'private metadata recovery requires an explicitly dirty private candidate'
  private_metadata_args=(--private-rpm-policy "$LUMA_OS_PRIVATE_RPM_PERMISSION_POLICY")
fi
python3 "$luma_os_repo_root/scripts/os/lib/repair_import_metadata.py" capture \
  "$import_repo" "$merge" "$image_root" "$LUMA_IMAGE_ID" \
  "$directory_manifest" "$directory_tar" "$modes" "${private_metadata_args[@]}" >>"$log"
release_image_mount
trap - EXIT HUP INT TERM

grep -q ' /usr/bin/sudo$' "$modes" || luma_os_die "the image mode list is incomplete (no /usr/bin/sudo): $modes"
repair_tar="$build_dir/mode-repair.tar"
python3 "$luma_os_repo_root/scripts/os/lib/repair_modes.py" tar "$import_repo" "$merge" "$modes" "$repair_tar" \
  >"$build_dir/mode-repair.txt" || luma_os_die 'could not prepare the file mode repair'
tree_args=(--tree="ref=$merge")
if [ -s "$build_dir/mode-repair.txt" ]; then
  tree_args+=(--tree="tar=$repair_tar")
  luma_os_log "restoring image modes the import changed: $(awk '{ printf "%s %s->%s; ", $1, $2, $3 }' "$build_dir/mode-repair.txt")"
fi
# This final overlay also restores metadata for sensitive copied files.
tree_args+=(--tree="tar=$directory_tar")

luma_os_log 'copying the tree into the candidate repository'
ostree pull-local --repo="$candidate_repo" --untrusted "$import_repo" "$merge" >>"$log" 2>&1

# Channel history: the parent is the channel's published head. Its commit
# object (not its content) is copied so history and deltas can refer to it.
parent=
if [ -f "$published_repo/config" ]; then
  parent=$(ostree rev-parse --repo="$published_repo" "$ref" 2>/dev/null || true)
elif [ "${LUMA_EXPORT_FIRST_RELEASE:-}" != 1 ]; then
  luma_os_die "no published repository at $published_repo (not mounted?); set LUMA_EXPORT_FIRST_RELEASE=1 for a first release"
fi
if [ -n "$parent" ]; then
  ostree pull-local --repo="$candidate_repo" --commit-metadata-only --untrusted \
    "$published_repo" "$parent" >>"$log" 2>&1
fi

# rpm-ostree's package list metadata, from the build's own inventory minus the
# packages built-in Mods carry (build-mod-layers.py takes them out of the rpm
# database; their manifests in the tree are the record). rpm-ostree diffs this
# list against the rpm database of each deployment it layers on the commit and
# refuses a live install when packages seem to go ("packages would be
# removed"), so the list must be exactly the tree's rpm database: checked here.
pkg_check=$(mktemp -d "$build_dir/.pkglist-check.XXXXXX")
# Copies, never hardlinks: rpm may write beside the database it opens.
ostree checkout --repo="$import_repo" -U --force-copy --subpath=/usr/share/rpm "$merge" "$pkg_check/rpm"
mods_dir=
if ostree ls --repo="$import_repo" "$merge" /usr/share/luma/mods/builtin >/dev/null 2>&1; then
  ostree checkout --repo="$import_repo" -U --force-copy --subpath=/usr/share/luma/mods/builtin "$merge" "$pkg_check/mods"
  mods_dir=$pkg_check/mods
fi
python3 "$luma_os_repo_root/scripts/os/lib/ostree_metadata.py" rpmdb-check \
  "$build_dir/packages-installed.tsv" "$pkg_check/rpm" ${mods_dir:+"$mods_dir"} >>"$log" 2>&1 ||
  luma_os_die "the package list is not the tree's rpm database (see $log)"
pkglist=$(python3 "$luma_os_repo_root/scripts/os/lib/ostree_metadata.py" pkglist \
  "$build_dir/packages-installed.tsv" ${mods_dir:+"$mods_dir"})
rm -rf "$pkg_check"
bootable=$(ostree show --repo="$import_repo" --print-metadata-key=ostree.bootable "$merge" 2>/dev/null || echo true)
linux=$(ostree show --repo="$import_repo" --print-metadata-key=ostree.linux "$merge" 2>/dev/null || printf "'%s'" "$kver")
provenance_sha=$(luma_os_sha256 "$build_dir/provenance.json")
sbom_sha=$(luma_os_sha256 "$build_dir/sbom.spdx.json")
base_digest=${LUMA_BASE_IMAGE#*@}
timestamp=$LUMA_BUILD_COMPLETED

metadata_file="$build_dir/commit-metadata.args"
{
  printf -- '--add-metadata-string=version=%s\n' "$LUMA_OS_VERSION"
  printf -- '--add-metadata=ostree.bootable=%s\n' "$bootable"
  printf -- '--add-metadata=ostree.linux=%s\n' "$linux"
  printf -- '--add-metadata-string=org.projectluma.build-id=%s\n' "$build_id"
  printf -- '--add-metadata-string=org.projectluma.build-version=%s\n' "$LUMA_OS_VERSION"
  printf -- '--add-metadata-string=org.projectluma.channel=%s\n' "$channel"
  printf -- '--add-metadata-string=org.projectluma.architecture=%s\n' "$LUMA_OS_ARCH"
  # luma-update on a hardware target accepts only commits that name it.
  [ -z "${LUMA_OS_HARDWARE_TARGET:-}" ] ||
    printf -- '--add-metadata-string=org.projectluma.hardware-target=%s\n' "$LUMA_OS_HARDWARE_TARGET"
  # The release's name as people see it (os-release PRETTY_NAME, ADR-040).
  [ -z "${LUMA_DISPLAY_NAME:-}" ] ||
    printf -- '--add-metadata-string=org.projectluma.display-name=%s\n' "$LUMA_DISPLAY_NAME"
  printf -- '--add-metadata-string=org.projectluma.source-revision=%s\n' "$LUMA_SOURCE_REVISION"
  printf -- '--add-metadata-string=org.projectluma.source-dirty=%s\n' "$LUMA_SOURCE_DIRTY"
  [ -z "${LUMA_SOURCE_SNAPSHOT_SHA256:-}" ] || printf -- '--add-metadata-string=org.projectluma.source-snapshot-sha256=%s\n' "$LUMA_SOURCE_SNAPSHOT_SHA256"
  [ -z "${LUMA_RELEASE_CHECKS_SHA256:-}" ] || printf -- '--add-metadata-string=org.projectluma.release-checks-sha256=%s\n' "$LUMA_RELEASE_CHECKS_SHA256"
  printf -- '--add-metadata-string=org.projectluma.base-image-digest=%s\n' "$base_digest"
  printf -- '--add-metadata-string=org.projectluma.provenance-sha256=%s\n' "$provenance_sha"
  printf -- '--add-metadata-string=org.projectluma.sbom-sha256=%s\n' "$sbom_sha"
  if [ -n "${LUMA_OS_PRIVATE_RPM_PERMISSION_POLICY:-}" ]; then
    printf -- '--add-metadata-string=org.projectluma.private-metadata-policy-sha256=%s\n' "$(luma_os_sha256 "$LUMA_OS_PRIVATE_RPM_PERMISSION_POLICY")"
  fi
  printf -- '--add-metadata-string=org.projectluma.image-tree=%s\n' "$merge"
  printf -- '--add-metadata=rpmostree.rpmdb.pkglist=%s\n' "$pkglist"
} >"$metadata_file"
mapfile -t metadata_args <"$metadata_file"
parent_args=(--orphan)
[ -n "$parent" ] && parent_args=(--orphan --parent="$parent")

candidate=$(ostree commit --repo="$candidate_repo" \
  "${parent_args[@]}" \
  "${tree_args[@]}" \
  --bind-ref="$ref" \
  --timestamp="$timestamp" \
  --subject="${LUMA_DISPLAY_NAME:-Luma} $LUMA_OS_VERSION" \
  --body="Build $build_id from source $LUMA_SOURCE_REVISION" \
  "${metadata_args[@]}")
[[ "$candidate" =~ ^[0-9a-f]{64}$ ]] || luma_os_die 'candidate commit failed'

python3 "$luma_os_repo_root/scripts/os/lib/repair_import_metadata.py" verify \
  "$candidate_repo" "$merge" "$candidate" "$directory_manifest" "$modes" >>"$log" ||
  luma_os_die 'candidate differs beyond exact image directory metadata and sensitive file mode repairs'
python3 "$luma_os_repo_root/scripts/os/lib/repair_modes.py" check "$candidate_repo" "$candidate" "$modes" >>"$log" ||
  luma_os_die "candidate commit has file modes that differ from the image (see $log)"

# A keyless native builder stops here. No signed-export success file or
# channel ref is written until the authorized release signer finishes it.
# Built-in Mod data (mods-builtin.json from the build): one deterministic
# commit per data set, on its own ref beside the OS ref. The same package
# always gives the same commit, so an unchanged data set costs nothing.
: >"$build_dir/mod-data.env"
if [ -s "$build_dir/mods-builtin.json" ]; then
  mod_policy_root=$(luma_os_podman image mount "$LUMA_IMAGE_ID")
  while IFS=$'\t' read -r mod_name data_name ref_template nevra; do
    [ -n "$mod_name" ] || continue
    data_ref=${ref_template//\{major\}/$LUMA_OS_MAJOR}
    data_ref=${data_ref//\{arch\}/$LUMA_OS_ARCH}
    data_ref=${data_ref//\{channel\}/$channel}
    data_rpm="$build_dir/packages/Packages/${nevra}.rpm"
    [ -f "$data_rpm" ] || luma_os_die "Mod data package is not in the build repository: $nevra"
    reuse_args=()
    [ ! -f "$published_repo/config" ] || reuse_args=(--reuse-repo "$published_repo")
    data_started=$SECONDS
    data_commit=$(python3 "$luma_os_repo_root/src/luma-mods/luma_mods/data_refs.py" export \
      --repo "$candidate_repo" --manifest "$build_dir/mods-builtin.json" --mod "$mod_name" --data "$data_name" \
      --rpm "$data_rpm" --policy-root "$mod_policy_root" --ref "$data_ref" --work "$LUMA_OS_ROOT/tmp" \
      "${reuse_args[@]}" 2>>"$log" | tail -n 1)
    [[ "$data_commit" =~ ^[0-9a-f]{64}$ ]] || luma_os_die "Mod data commit failed for $mod_name/$data_name (see $log)"
    printf '%s %s\n' "$data_ref" "$data_commit" >>"$build_dir/mod-data.env"
    luma_os_log "Mod data $mod_name/$data_name: $data_commit on $data_ref ($((SECONDS - data_started)) s)"
  done < <(python3 -c '
import json, sys
for mod in json.load(open(sys.argv[1])):
    for data in mod.get("data", []):
        print("\t".join((mod["name"], data["name"], data["ref"], data["nevra"])))
' "$build_dir/mods-builtin.json")
  luma_os_podman image unmount "$LUMA_IMAGE_ID" >/dev/null
fi
# The first-boot app bundles whose inventory is in the tree: one commit on its
# own ref, the same commit while the sealed baseline is the same.
app_ref=$(luma_os_app_baseline_ref "$ref")
app_source=${LUMA_OS_APP_BASELINE:-$(cat "$build_dir/app-baseline-source" 2>/dev/null || true)}
[ -d "$app_source" ] || luma_os_die "the build's app baseline folder is missing: ${app_source:-not recorded}"
app_args=()
[ ! -f "$published_repo/config" ] || app_args+=(--reuse-repo "$published_repo")
for app_channel in $LUMA_OS_CHANNELS; do app_args+=(--bind-ref "${app_ref%/*}/$app_channel"); done
app_policy_root=$(luma_os_podman image mount "$LUMA_IMAGE_ID")
app_commit=$(python3 "$luma_os_repo_root/scripts/os/lib/app_baseline_ref.py" export \
  --repo "$candidate_repo" --baseline "$app_source" --arch "$LUMA_OS_ARCH" --policy-root "$app_policy_root" \
  --ref "$app_ref" --collection-id "$LUMA_OS_COLLECTION_ID" --timestamp "$timestamp" \
  --work "$LUMA_OS_ROOT/tmp" "${app_args[@]}" 2>>"$log" | tail -n 1)
luma_os_podman image unmount "$LUMA_IMAGE_ID" >/dev/null
[[ "$app_commit" =~ ^[0-9a-f]{64}$ ]] || luma_os_die "app baseline commit failed (see $log)"
luma_os_app_baseline_check "$candidate_repo" "$candidate" "$app_commit" >>"$log"
printf '%s %s\n' "$app_ref" "$app_commit" >>"$build_dir/mod-data.env"
luma_os_log "first-boot apps: $app_commit on $app_ref"
if [ "$prepare_only" = 1 ]; then
  [ ! -e "$build_dir/export.env" ] || luma_os_die 'build already has a completed signed export'
  root_dirtree=$(python3 "$luma_os_repo_root/scripts/os/lib/ostree_metadata.py" root-dirtree "$candidate_repo" "$candidate")
  python3 "$luma_os_repo_root/scripts/os/lib/prepared_export.py" capture \
    --build-dir "$build_dir" --candidate "$candidate" --tree-commit "$merge" \
    --parent "$parent" --ref "$ref" --kernel "$kver" --root-dirtree "$root_dirtree"
  python3 "$luma_os_repo_root/scripts/os/lib/prepared_export.py" verify \
    --build-dir "$build_dir" --receipt-sha256 "$(luma_os_sha256 "$build_dir/export-prepared.json")" \
    --source-revision "$LUMA_SOURCE_REVISION" --image-id "$LUMA_IMAGE_ID" \
    --parent "$parent" --repo "$candidate_repo" --env-output "$build_dir/export-prepared.env"
  luma_os_log "prepared unsigned candidate $candidate; release signing and qualification are pending"
  exit 0
fi

luma_os_gpg_unlock
trap luma_os_gpg_lock EXIT
ostree gpg-sign --repo="$candidate_repo" --gpg-homedir="$(luma_os_gpg_home)" \
  "$candidate" "$(luma_os_gpg_fingerprint)"
ostree refs --repo="$candidate_repo" --create="$ref" --force "$candidate" 2>/dev/null ||
  ostree reset --repo="$candidate_repo" "$ref" "$candidate"
luma_os_mod_data_sign "$candidate_repo" "$build_dir/mod-data.env"
[ "$(ostree rev-parse --repo="$candidate_repo" "$ref")" = "$candidate" ] ||
  luma_os_die 'candidate ref did not move'
ostree summary --repo="$candidate_repo" --update \
  --gpg-sign="$(luma_os_gpg_fingerprint)" --gpg-homedir="$(luma_os_gpg_home)"
luma_os_gpg_lock
body_index_sha=
if [ "${LUMA_OS_CAPTURE_PAYLOAD_BODIES:-0}" = 1 ]; then
  body_args=()
  if [ -n "${LUMA_OS_PREVIOUS_BODY_INDEX:-}" ]; then
    body_args=(--previous "$LUMA_OS_PREVIOUS_BODY_INDEX" --previous-sha256 "${LUMA_OS_PREVIOUS_BODY_INDEX_SHA256:?}")
  fi
  body_index_sha=$(python3 "$luma_os_repo_root/scripts/install/atlas-iso/payload-object-reuse.py" \
    --scope candidate-cache --repository "$candidate_repo" --output "$build_dir/payload-object-bodies.json" \
    --source-revision "$LUMA_SOURCE_REVISION" --candidate "$candidate" \
    --architecture "$LUMA_OS_ARCH" --profile "$LUMA_OS_PROFILE" --ref "$ref" "${body_args[@]}" 2>>"$log")
  printf 'PAYLOAD_CACHE_INDEX_SHA256=%s\n' "$body_index_sha" >>"$log"
fi
trap - EXIT

# Release the import staging content; the candidate repository owns it now.
ostree refs --repo="$import_repo" --delete ostree/container >/dev/null 2>&1 || true
ostree prune --repo="$import_repo" --refs-only >>"$log" 2>&1 || true

root_dirtree=$(python3 "$luma_os_repo_root/scripts/os/lib/ostree_metadata.py" root-dirtree "$candidate_repo" "$candidate")
cat >"$build_dir/export.env" <<EOF
LUMA_EXPORT_REF=$ref
LUMA_EXPORT_TREE_COMMIT=$merge
LUMA_EXPORT_CANDIDATE=$candidate
LUMA_EXPORT_PARENT=$parent
LUMA_EXPORT_ROOT_DIRTREE=$root_dirtree
LUMA_EXPORT_KERNEL=$kver
LUMA_EXPORT_BODY_INDEX_SHA256=$body_index_sha
LUMA_EXPORT_MOD_DATA=$(awk '{ printf "%s%s=%s", (NR > 1 ? "," : ""), $1, $2 }' "$build_dir/mod-data.env")
LUMA_EXPORT_COMPLETED=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF
luma_os_log "candidate $candidate on $ref (parent ${parent:-none})"
printf '%s\n' "$candidate"
