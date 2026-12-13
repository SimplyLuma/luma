# SPDX-License-Identifier: Apache-2.0
# Shared helpers for the Luma OS release pipeline. Sourced, never executed.
#
# Everything the pipeline writes on a build host lives below LUMA_OS_ROOT, a
# dedicated volume. Private signing material lives below LUMA_OS_KEYS and its
# passphrases below LUMA_OS_SECRETS; neither is ever copied anywhere else.

shopt -s inherit_errexit

luma_os_repo_root=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)

: "${LUMA_OS_ROOT:=/mnt/luma-secondary/luma-build/os-release/fs}"
: "${LUMA_OS_KEYS:=$LUMA_OS_ROOT/keys}"
: "${LUMA_OS_SECRETS:=/root/luma-os-release-secrets}"
: "${LUMA_OS_TOOLS_IMAGE_NAME:=localhost/luma-os/tools}"
: "${LUMA_OS_IMAGE_NAME:=localhost/luma-os/desktop}"
# The build host's other Luma work refuses to run while this VM is in an
# unexpected state; the OS pipeline follows the same protection.
: "${LUMA_OS_PROTECTED_VM:=viola-windows-builder}"

luma_os_log() {
  printf '%s os-release: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2
}

luma_os_die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

# Read KEY=value lines without evaluating them (values may contain spaces).
luma_os_load_env() {
  local file=$1 key value
  [ -r "$file" ] || luma_os_die "contract file is missing: $file"
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) continue ;; esac
    key=${line%%=*}
    value=${line#*=}
    [[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] || luma_os_die "invalid key in $file: $key"
    printf -v "$key" '%s' "$value"
    export "${key?}"
  done <"$file"
}

: "${LUMA_OS_PROFILE:=full}"
export LUMA_OS_PROFILE
# Empty: the generic desktop. Otherwise a hardware target from
# config/os/desktop-targets.json (its own packages, kernel and ref).
: "${LUMA_OS_HARDWARE_TARGET:=}"
export LUMA_OS_HARDWARE_TARGET
luma_os_load_env "$luma_os_repo_root/config/os/release.env"

# The default remains x86_64 for existing callers. A selected target changes
# package/base/update identities together; it never changes source releases.
luma_os_select_architecture() {
  local architecture=$1 contract
  contract=$(python3 "$luma_os_repo_root/scripts/os/lib/desktop_target.py" \
    --arch "$architecture" --profile "$LUMA_OS_PROFILE" --hardware-target "$LUMA_OS_HARDWARE_TARGET" \
    contract) || luma_os_die 'invalid desktop target'
  luma_os_load_env <(printf '%s\n' "$contract")
  export LUMA_TARGET_ARCHITECTURE=$architecture
}
if [ -n "${LUMA_TARGET_ARCHITECTURE:-}" ]; then
  luma_os_select_architecture "$LUMA_TARGET_ARCHITECTURE"
fi

luma_os_desktop_packages() {
  python3 "$luma_os_repo_root/scripts/os/lib/desktop_target.py" \
    --root "${1:-$luma_os_repo_root}" --arch "$LUMA_OS_ARCH" --profile "$LUMA_OS_PROFILE" \
    --hardware-target "$LUMA_OS_HARDWARE_TARGET" "${2:-pins}"
}

# A build record selects its architecture/profile before any path or ref is
# derived. Older records without an explicit profile retain the full desktop.
luma_os_load_build_env() {
  export LUMA_OS_PROFILE=full LUMA_OS_HARDWARE_TARGET=
  luma_os_load_env "$1"
  luma_os_select_architecture "$LUMA_OS_ARCH"
}

# Metadata/media namespaces differ; OSTree objects, refs and signed summaries
# continue to share the canonical channel repository.
luma_os_arch_path() {
  case "$LUMA_OS_ARCH" in
    x86_64) printf '%s\n' "$1" ;;
    aarch64) printf '%s/aarch64\n' "${1%/}" ;;
    *) luma_os_die 'unsupported desktop architecture namespace' ;;
  esac
}
luma_os_releases_path() { luma_os_arch_path "$1/luma/releases"; }

# New publishers serialize the shared summary, while also honoring the locks
# used by already deployed per-channel publishers. Pruning uses this boundary
# too because it can replace the signed repository summary.
luma_os_publication_lock() {
  [ "${luma_os_publication_lock_initialized:-0}" != 1 ] ||
    luma_os_die 'publication locks are already acquired in this shell'
  install -d -m 0700 "$LUMA_OS_ROOT/locks"
  legacy_publication_fds=()
  local legacy_channel legacy_fd inherited_map inherited_key inherited_fd repository_fd
  local -A inherited_publication_fds=()
  if [ -n "${LUMA_OS_PUBLICATION_LOCK_FDS:-}" ]; then
    inherited_map=$(python3 "$luma_os_repo_root/scripts/os/lib/publication_lock_fds.py" \
      --root "$LUMA_OS_ROOT" --channels $LUMA_OS_CHANNELS) ||
      luma_os_die 'inherited publication lock validation failed'
    while read -r inherited_key inherited_fd; do
      [ -z "$inherited_key" ] || inherited_publication_fds[$inherited_key]=$inherited_fd
    done <<<"$inherited_map"
  fi
  for legacy_channel in $LUMA_OS_CHANNELS; do
    if [ -n "${inherited_publication_fds[$legacy_channel]:-}" ]; then
      legacy_fd=${inherited_publication_fds[$legacy_channel]}
    else
      exec {legacy_fd}>"$LUMA_OS_ROOT/locks/publish-$legacy_channel.lock"
    fi
    flock -n "$legacy_fd" || luma_os_die "a legacy $legacy_channel publication is running"
    legacy_publication_fds+=("$legacy_fd")
  done
  if [ -n "${inherited_publication_fds[repository]:-}" ]; then
    repository_fd=${inherited_publication_fds[repository]}
  elif [ -n "${LUMA_OS_PUBLICATION_LOCK_FDS:-}" ]; then
    # An inherited channel may itself use FD6. Never overwrite it while
    # acquiring the missing shared repository lock in a partial map.
    exec {repository_fd}>"$LUMA_OS_ROOT/locks/publish-repository.lock"
  else
    exec 6>"$LUMA_OS_ROOT/locks/publish-repository.lock"
    repository_fd=6
  fi
  flock -n "$repository_fd" || luma_os_die 'another shared-repository publication is running'
  luma_os_repository_publication_fd=$repository_fd
  luma_os_publication_lock_initialized=1
}

luma_os_require_root() {
  [ "$(id -u)" -eq 0 ] || luma_os_die "$(basename "$0") must run as root on the build host"
}

luma_os_require_tools() {
  local tool
  for tool in "$@"; do
    command -v "$tool" >/dev/null 2>&1 || luma_os_die "required tool is missing: $tool"
  done
}

luma_os_channel_ref() {
  local channel=$1
  case " $LUMA_OS_CHANNELS " in
    *" $channel "*) printf '%s/%s\n' "$LUMA_OS_REF_PREFIX" "$channel" ;;
    *) luma_os_die "unknown channel: $channel" ;;
  esac
}

luma_os_channel_is_preview() {
  case " $LUMA_OS_PREVIEW_CHANNELS " in *" $1 "*) return 0 ;; esac
  return 1
}

# The archive repository a channel's ref lives in. The contract keeps
# legacy preview support, while current Beta and Nightly are public too.
luma_os_channel_repo() {
  if luma_os_channel_is_preview "$1"; then
    printf '%s\n' "$LUMA_OS_ROOT/publish/preview-repo"
  else
    printf '%s\n' "$LUMA_OS_ROOT/publish/public-repo"
  fi
}

# Every container the pipeline starts lives in luma-os.slice, whose memory and
# CPU caps (set by luma_os_ensure_slice) also bound the scripts that run-capped
# starts there. A podman container would otherwise escape the caps of the unit
# that started it: podman places containers in their own scopes.
: "${LUMA_OS_SLICE:=luma-os.slice}"
luma_os_podman() {
  local command=${1:-}
  case "$command" in
    run|build|create)
      shift
      CONTAINERS_STORAGE_CONF="$LUMA_OS_ROOT/etc/storage.conf" TMPDIR="$LUMA_OS_ROOT/tmp" \
        podman "$command" --cgroup-parent="$LUMA_OS_SLICE" "$@"
      ;;
    *)
      CONTAINERS_STORAGE_CONF="$LUMA_OS_ROOT/etc/storage.conf" TMPDIR="$LUMA_OS_ROOT/tmp" \
        podman "$@"
      ;;
  esac
}

luma_os_ensure_slice() {
  systemctl set-property --runtime "$LUMA_OS_SLICE" \
    CPUQuota=800% CPUWeight=20 MemoryHigh=14G MemoryMax=18G MemorySwapMax=2G \
    IOWeight=20 TasksMax=8192 >/dev/null
}

# Refuse to start while the protected VM is in an unexpected state, and report
# how much of the host is ours to use. Mirrors /srv/luma-build/bin/luma-build-run.
luma_os_check_host() {
  local state
  if command -v virsh >/dev/null 2>&1; then
    state=$(virsh domstate "$LUMA_OS_PROTECTED_VM" 2>/dev/null | tr -d '\r' || true)
    case "$state" in
      running|shut\ off|'') ;;
      *) luma_os_die "protected VM $LUMA_OS_PROTECTED_VM is $state; refusing OS pipeline work" ;;
    esac
  fi
  # Transaction tests run against a throwaway root and set
  # LUMA_OS_REQUIRE_VOLUME=0; production always requires the dedicated volume.
  if [ "${LUMA_OS_REQUIRE_VOLUME:-1}" != 0 ]; then
    mountpoint -q "$LUMA_OS_ROOT" || luma_os_die "OS release volume is not mounted: $LUMA_OS_ROOT"
  fi
}

# Free-space guard: both the dedicated volume and the disk that carries its
# sparse image file must keep head room, or the job refuses before writing.
luma_os_check_space() {
  local need_gib=$1 volume_free host_free image_dir
  volume_free=$(df --output=avail -B1G "$LUMA_OS_ROOT" | tail -n 1 | tr -d ' ')
  image_dir=$LUMA_OS_ROOT
  local source backing
  source=$(findmnt -rn -o SOURCE --target "$LUMA_OS_ROOT" || true)
  case "$source" in
    /dev/loop*)
      backing=$(losetup -nO BACK-FILE "$source" 2>/dev/null | head -n 1 | xargs || true)
      [ -n "$backing" ] && image_dir=$(dirname "$backing")
      ;;
  esac
  host_free=$(df --output=avail -B1G "$image_dir" | tail -n 1 | tr -d ' ')
  [ "${volume_free:-0}" -ge "$need_gib" ] ||
    luma_os_die "OS release volume has ${volume_free} GiB free; this step needs $need_gib GiB"
  # A sparse volume image takes new space on the disk that carries it only for
  # blocks it has not allocated yet. Blocks it holds but the volume does not use
  # (freed and not trimmed) are reused first, so the disk is asked only for
  # the rest, and never for more than the image can still grow.
  local host_need=$need_gib
  if [ -n "${backing:-}" ] && [ -f "$backing" ]; then
    local size_gib allocated_gib used_gib held_free
    size_gib=$(( $(stat -c %s "$backing") / 1073741824 ))
    allocated_gib=$(( $(stat -c %b "$backing") * $(stat -c %B "$backing") / 1073741824 ))
    used_gib=$(df --output=used -B1G "$LUMA_OS_ROOT" | tail -n 1 | tr -d ' ')
    held_free=$((allocated_gib - used_gib))
    [ "$held_free" -ge 0 ] || held_free=0
    host_need=$((need_gib - held_free))
    [ "$host_need" -ge 0 ] || host_need=0
    [ $((size_gib - allocated_gib)) -ge "$host_need" ] || host_need=$((size_gib - allocated_gib))
  fi
  # The disk is shared: a run that would leave it with less than the reserve
  # (LUMA_OS_HOST_RESERVE_GIB, default 10) does not start, because a full
  # host filesystem takes every agent's work down with it.
  local reserve=${LUMA_OS_HOST_RESERVE_GIB:-10}
  [ "${host_free:-0}" -ge $((host_need + reserve)) ] ||
    luma_os_die "disk carrying the OS release volume has ${host_free} GiB free; this step may grow the volume image by $host_need GiB and must leave $reserve GiB"
}

# luma_os_release_files REVISION DIR: the files a release is checked against
# (its image contract, desktop smoke test, package pins, release contract and
# installer boot policy), exactly as committed at the revision the image was
# built from. The pipeline's own scripts may be newer (a resumed night, media
# verified later), but a release is always judged by its own tests.
luma_os_release_files() {
  local revision=$1 dir=$2 build_dir=${3:-}
  if [ -n "$build_dir" ] && [ "${LUMA_SOURCE_DIRTY:-false}" = true ]; then
    [ -n "${LUMA_SOURCE_SNAPSHOT_SHA256:-}" ] && [ -n "${LUMA_RELEASE_CHECKS_SHA256:-}" ] || \
      luma_os_die 'dirty source has no privately bound release checks'
    local admission private_checks
    admission=$(python3 "$luma_os_repo_root/scripts/os/lib/source_snapshot.py" admit \
      --bundle "$build_dir/source-checks" --revision "$revision" \
      --snapshot-sha "$LUMA_SOURCE_SNAPSHOT_SHA256" --checks-sha "$LUMA_RELEASE_CHECKS_SHA256" \
      --provenance "$build_dir/provenance.json") || luma_os_die 'private release checks do not match image provenance'
    private_checks=$(printf '%s' "$admission" | python3 -c 'import json,sys; print(json.load(sys.stdin)["release_checks_root"])')
    [ ! -e "$dir" ] || luma_os_die 'private release-check output already exists'
    install -d -m 0755 "$dir"
    cp -a -- "$private_checks/." "$dir/"
    return
  fi
  [ -z "${LUMA_SOURCE_SNAPSHOT_SHA256:-}" ] && [ -z "${LUMA_RELEASE_CHECKS_SHA256:-}" ] || luma_os_die 'private snapshot cannot use the clean Git release-check path'
  [ -n "$revision" ] && [ "$revision" != unknown ] || luma_os_die 'no source revision to take the release checks from'
  git -c "safe.directory=$luma_os_repo_root" -C "$luma_os_repo_root" cat-file -e "$revision^{commit}" 2>/dev/null ||
    git -c "safe.directory=$luma_os_repo_root" -C "$luma_os_repo_root" fetch --quiet origin "$revision" 2>/dev/null ||
    luma_os_die "source revision $revision is not in $luma_os_repo_root"
  rm -rf "$dir"
  install -d -m 0755 "$dir"
  git -c "safe.directory=$luma_os_repo_root" -C "$luma_os_repo_root" archive --format=tar "$revision" -- \
    tests/os/image-contract.sh tests/smoke/desktop.sh config/desktop/inputs.env \
    config/os/release.env config/boot/apply-grub-policy.sh tests/os/gate | tar -xf - -C "$dir"
}

# One VM job at a time. Gates, media verification and migration tests each
# need tens of GiB of disk images at their peak; two at once filled the volume
# and paused both VMs on I/O errors. luma_os_vm_lock [WAIT_SECONDS] waits for
# the lock (default four hours) and holds it until the calling script exits.
luma_os_vm_lock() {
  local wait=${1:-14400}
  install -d -m 0755 "$LUMA_OS_ROOT/locks"
  exec 9>"$LUMA_OS_ROOT/locks/vm-jobs.lock"
  if ! flock -n 9; then
    luma_os_log "waiting for the running VM job to finish (up to ${wait}s)"
    flock -w "$wait" 9 || luma_os_die 'another VM job still holds the VM lock'
  fi
}

luma_os_tools_image() {
  local digest tag fedora_image host_arch image_key image_arch expected_arch
  host_arch=$(uname -m)
  case "$host_arch" in
    x86_64) image_key=FEDORA_RPM_BUILD_CONTAINER; expected_arch=amd64 ;;
    aarch64|arm64) host_arch=aarch64; image_key=FEDORA_RPM_BUILD_CONTAINER_AARCH64; expected_arch=arm64 ;;
    *) luma_os_die "unsupported release tools host architecture: $host_arch" ;;
  esac
  fedora_image=$(awk -F= -v key="$image_key" '$1 == key { print $2 }' \
    "$luma_os_repo_root/config/desktop/inputs.env")
  [ -n "$fedora_image" ] || luma_os_die "$image_key is not pinned"
  digest=$({ cat "$luma_os_repo_root/image/os-tools/Containerfile"; printf '%s\n' "$fedora_image"; } | sha256sum | cut -c1-16)
  tag="$LUMA_OS_TOOLS_IMAGE_NAME:$digest"
  if ! luma_os_podman image exists "$tag"; then
    luma_os_log "building tools image $tag"
    luma_os_podman build --arch "$host_arch" --security-opt label=disable \
      --build-arg "FEDORA_IMAGE=$fedora_image" \
      -t "$tag" -f "$luma_os_repo_root/image/os-tools/Containerfile" \
      "$luma_os_repo_root/image/os-tools" >&2
  fi
  image_arch=$(luma_os_podman image inspect --format '{{.Architecture}}' "$tag")
  [ "$image_arch" = "$expected_arch" ] || luma_os_die 'release tools image differs from executing host architecture'
  printf '%s\n' "$tag"
}

# Run a command in the tools container with the given host directories mounted
# at the same paths. The container has no network unless LUMA_OS_TOOLS_NETWORK=1.
luma_os_tools() {
  local image network=none mounts=() dir
  image=$(luma_os_tools_image)
  [ "${LUMA_OS_TOOLS_NETWORK:-0}" = 1 ] && network=host
  for dir in ${LUMA_OS_TOOLS_MOUNTS:-}; do
    mounts+=(--volume "$dir:$dir")
  done
  # Secrets reach the container as environment from a root-only file, never
  # as command-line arguments.
  [ -z "${LUMA_OS_TOOLS_ENV_FILE:-}" ] || mounts+=(--env-file "$LUMA_OS_TOOLS_ENV_FILE")
  luma_os_podman run --rm --interactive --security-opt label=disable \
    --network "$network" "${mounts[@]}" \
    --env LANG=C.UTF-8 "$image" "$@"
}

# Webroot generations the dl origin may still serve objects from: the newest
# generation, and every older one that was still the switched generation less
# than HOURS ago (its successor is younger than HOURS). A client can hold the
# summary of any of them, so the origin keeps their objects; stage-webroot.sh
# never removes them and sync-to-cdn.sh prunes the origin to exactly their
# union. Generation names are their UTC switch times (stage-webroot.sh).
luma_os_served_generations() {
  local generations=$1 hours=$2 horizon names=() i stamp
  horizon=$(( $(date -u +%s) - hours * 3600 ))
  mapfile -t names < <(find "$generations" -mindepth 1 -maxdepth 1 -type d \
    -regextype posix-extended -regex '.*/[0-9]{8}T[0-9]{6}Z' -printf '%f\n' | LC_ALL=C sort)
  for ((i = 0; i < ${#names[@]}; i++)); do
    if [ $((i + 1)) -lt ${#names[@]} ]; then
      stamp=${names[i + 1]}
      stamp=$(date -u -d "${stamp:0:4}-${stamp:4:2}-${stamp:6:2} ${stamp:9:2}:${stamp:11:2}:${stamp:13:2}" +%s)
      [ "$stamp" -gt "$horizon" ] || continue
    fi
    printf '%s\n' "$generations/${names[i]}"
  done
}

# GnuPG home and fingerprint of the Luma OS Release key.
luma_os_gpg_home() { printf '%s\n' "$LUMA_OS_KEYS/os-release-gnupg"; }

luma_os_gpg_fingerprint() {
  local file="$LUMA_OS_KEYS/os-release-fingerprint.txt"
  [ -s "$file" ] || luma_os_die 'no Luma OS Release key; run scripts/os/generate-release-keys.sh'
  tr -d ' \n' <"$file"
}

# Load the release key's passphrase into its agent for this job, and forget it
# again on exit. The passphrase file is root-only and never leaves the host.
luma_os_gpg_unlock() {
  local home fingerprint keygrip passphrase_file
  home=$(luma_os_gpg_home)
  fingerprint=$(luma_os_gpg_fingerprint)
  passphrase_file="$LUMA_OS_SECRETS/os-release-gpg.passphrase"
  [ -r "$passphrase_file" ] || luma_os_die "release key passphrase is unavailable: $passphrase_file"
  keygrip=$(gpg --batch --homedir "$home" --with-colons --with-keygrip \
    --list-secret-keys "$fingerprint" | awk -F: '$1 == "grp" { print $10; exit }')
  [ -n "$keygrip" ] || luma_os_die 'release key has no secret key material on this host'
  grep -qx 'allow-preset-passphrase' "$home/gpg-agent.conf" 2>/dev/null ||
    luma_os_die "release keyring does not allow a preset passphrase: $home/gpg-agent.conf"
  GNUPGHOME="$home" gpg-connect-agent /bye >/dev/null 2>&1
  GNUPGHOME="$home" /usr/libexec/gpg-preset-passphrase --preset "$keygrip" \
    <"$passphrase_file" || luma_os_die 'could not unlock the release key'
  LUMA_OS_GPG_KEYGRIP=$keygrip
}

luma_os_gpg_lock() {
  local home
  home=$(luma_os_gpg_home)
  if [ -n "${LUMA_OS_GPG_KEYGRIP:-}" ]; then
    GNUPGHOME="$home" /usr/libexec/gpg-preset-passphrase --forget \
      "$LUMA_OS_GPG_KEYGRIP" >/dev/null 2>&1 || true
  fi
  gpgconf --homedir "$home" --kill gpg-agent >/dev/null 2>&1 || true
}

# Tree creation can outlive the signing agent's preset. Finish it before
# unlocking, and return a commit only after its detached signature succeeds.
# Sign each built-in Mod data commit listed in FILE ("ref commit" lines) with
# the OS release key and point its ref at it in REPO. A data commit reused from
# the published repository already carries that signature. Needs the key
# unlocked (luma_os_gpg_unlock).
luma_os_mod_data_sign() {
  local repo=$1 list=$2 data_ref data_commit
  [ -s "$list" ] || return 0
  while read -r data_ref data_commit; do
    [ -n "$data_ref" ] || continue
    if ! ostree show --repo="$repo" --print-detached-metadata-key=ostree.gpgsigs "$data_commit" >/dev/null 2>&1; then
      ostree gpg-sign --repo="$repo" --gpg-homedir="$(luma_os_gpg_home)" "$data_commit" "$(luma_os_gpg_fingerprint)"
    fi
    ostree refs --repo="$repo" --create="$data_ref" --force "$data_commit" 2>/dev/null ||
      ostree reset --repo="$repo" "$data_ref" "$data_commit"
    [ "$(ostree rev-parse --repo="$repo" "$data_ref")" = "$data_commit" ] || luma_os_die "Mod data ref did not move: $data_ref"
  done <"$list"
}

# The first-boot app bundles are a data commit beside the OS commit
# (scripts/os/lib/app_baseline_ref.py), listed with the Mod data.
luma_os_app_baseline_ref() { printf 'luma/mods/%s/app-baseline/%s\n' "$(cut -d/ -f2,3 <<<"$1")" "${1##*/}"; }

# luma_os_app_baseline_check REPO OS_COMMIT [DATA_COMMIT | OS_REF]: the bundles
# the OS commit's inventory names are in REPO, complete. Prints the data
# commit, or "carried" for an OS commit that still has the bundles itself.
luma_os_app_baseline_check() {
  local args=(--repo "$1" --os-commit "$2")
  case "$3" in luma/*) args+=(--os-ref "$3") ;; *) args+=(--data-commit "$3") ;; esac
  python3 "$luma_os_repo_root/scripts/os/lib/app_baseline_ref.py" check "${args[@]}" ||
    luma_os_die "the first-boot apps of $2 are missing or incomplete in $1"
}

luma_os_commit_and_sign() {
  local repository=$1 commit
  shift
  commit=$(ostree commit --repo="$repository" "$@") || return $?
  [[ "$commit" =~ ^[0-9a-f]{64}$ ]] || return 1
  luma_os_gpg_unlock || return $?
  ostree gpg-sign --repo="$repository" --gpg-homedir="$(luma_os_gpg_home)" \
    "$commit" "$(luma_os_gpg_fingerprint)" >&2 || return $?
  printf '%s\n' "$commit"
}

luma_os_sha256() { sha256sum "$1" | awk '{ print $1 }'; }

luma_os_json_string() {
  python3 -c 'import json, sys; print(json.dumps(sys.argv[1]))' "$1"
}
