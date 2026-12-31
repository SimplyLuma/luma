#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build a deterministic, signed reatoll development RPM repository from an
# immutable set of already-signed RPMs. No package is re-signed and no private
# key is copied into the repository. The detached repomd.xml signature is
# generated with the caller's unlocked development key and verified with only
# the supplied public key.
#
# usage: build-reatoll-repository.sh --input DIR --output DIR --epoch SECONDS \
#   --public-key FILE --sign-homedir DIR --sign-key FPR --provenance FILE \
#   [--createrepo-c PATH]
set -euo pipefail
umask 022

fail() { printf 'build-reatoll-repository: %s\n' "$*" >&2; exit 1; }
usage() { sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2; }

input= output= epoch= public_key= sign_homedir= sign_key= provenance=
createrepo=$(command -v createrepo_c || true)
while [ "$#" -gt 0 ]; do
  case "$1" in
    --input|--output|--epoch|--public-key|--sign-homedir|--sign-key|--provenance|--createrepo-c)
      [ "$#" -ge 2 ] || usage
      case "$1" in
        --input) input=$2 ;;
        --output) output=$2 ;;
        --epoch) epoch=$2 ;;
        --public-key) public_key=$2 ;;
        --sign-homedir) sign_homedir=$2 ;;
        --sign-key) sign_key=$2 ;;
        --provenance) provenance=$2 ;;
        --createrepo-c) createrepo=$2 ;;
      esac
      shift 2
      ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done
[ -n "$input" ] && [ -n "$output" ] && [ -n "$epoch" ] && \
  [ -n "$public_key" ] && [ -n "$sign_homedir" ] && [ -n "$sign_key" ] && \
  [ -n "$provenance" ] && [ -n "$createrepo" ] || usage
case "$epoch" in ''|*[!0-9]*) fail '--epoch must be a non-negative integer' ;; esac
sign_key=$(printf '%s' "$sign_key" | tr 'a-f' 'A-F')
key_len=$(printf '%s' "$sign_key" | wc -c)
{ [ "$key_len" -eq 40 ] || [ "$key_len" -eq 64 ]; } || \
  fail '--sign-key must be a full OpenPGP fingerprint'
case "$sign_key" in *[!0-9A-F]*) fail 'invalid OpenPGP fingerprint' ;; esac

for command in rpm rpmkeys gpg gpgv gpgconf awk basename cp find grep mktemp mv \
  realpath sha256sum sort touch xargs; do
  command -v "$command" >/dev/null 2>&1 || fail "missing command: $command"
done
[ -x "$createrepo" ] || fail "createrepo_c is not executable: $createrepo"
input=$(realpath -e "$input")
public_key=$(realpath -e "$public_key")
sign_homedir=$(realpath -e "$sign_homedir")
output=$(realpath -m "$output")
provenance=$(realpath -m "$provenance")
[ -d "$input" ] || fail "input is not a directory: $input"
[ -d "$sign_homedir" ] || fail "signing homedir is not a directory: $sign_homedir"
[ -d "$(dirname "$output")" ] || fail 'output parent does not exist'
[ -d "$(dirname "$provenance")" ] || fail 'provenance parent does not exist'
[ ! -e "$output" ] || fail "refusing to replace existing output: $output"
[ ! -e "$provenance" ] || fail "refusing to replace existing provenance: $provenance"
[ "$output" != "$provenance" ] || fail 'output and provenance must differ'

verify=$(mktemp -d)
tmp=
prov_tmp=
cleanup() {
  if [ -d "$verify/gnupg" ]; then
    gpgconf --homedir "$verify/gnupg" --kill gpg-agent >/dev/null 2>&1 || true
  fi
  [ -z "$tmp" ] || rm -rf -- "$tmp"
  [ -z "$prov_tmp" ] || rm -f -- "$prov_tmp"
  [ -z "$verify" ] || rm -rf -- "$verify"
}
trap cleanup EXIT
install -d -m 0700 "$verify/gnupg" "$verify/rpmkeys"
gpg --batch --quiet --homedir "$verify/gnupg" --import "$public_key"
key_listing=$(gpg --batch --homedir "$verify/gnupg" --list-keys --with-colons)
primary_count=$(printf '%s\n' "$key_listing" | awk -F: '$1 == "pub" {n++} END {print n+0}')
[ "$primary_count" -eq 1 ] || fail 'public-key file must contain exactly one primary key'
primary_fpr=$(printf '%s\n' "$key_listing" | awk -F: '
  $1 == "pub" {primary=1; next}
  primary && $1 == "fpr" {print $10; exit}')
all_fprs=$(printf '%s\n' "$key_listing" | awk -F: '$1 == "fpr" {print $10}' | LC_ALL=C sort -u)
printf '%s\n' "$all_fprs" | grep -Fxq "$sign_key" || \
  fail 'signing fingerprint is not present in the supplied public key'
gpg --batch --homedir "$verify/gnupg" --export "$primary_fpr" > "$verify/public-key.gpg"
gpg --batch --homedir "$verify/gnupg" --armor --export "$primary_fpr" > "$verify/public-key.asc"
gpg --batch --homedir "$sign_homedir" --list-secret-keys "$sign_key" \
  >/dev/null 2>&1 || fail 'the signing homedir lacks the specified secret key'

rpmkeys --define '_keyring fs' --define "_keyringpath $verify/rpmkeys" \
  --import "$verify/public-key.asc" >/dev/null
check_rpm_signature() {
  local result status
  if ! result=$(rpmkeys --define '_keyring fs' \
    --define "_keyringpath $verify/rpmkeys" -K "$1" 2>&1); then
    printf '%s\n' "$result" >&2
    fail "RPM signature verification failed: $1"
  fi
  status=${result#*:}
  if printf '%s\n' "$status" | grep -Eiq 'NOKEY|MISSING KEY|NOT OK|FAILED'; then
    printf '%s\n' "$result" >&2
    fail "RPM has an invalid or unknown signature: $1"
  fi
  printf '%s\n' "$status" | grep -Fq 'signatures OK' || \
    fail "RPM has no accepted signature: $1"
}

shopt -s nullglob
set -- "$input"/*.rpm
[ "$#" -gt 0 ] || fail "no RPMs found in $input"
package_count=$#
for rpm_file in "$@"; do
  base=$(basename "$rpm_file")
  case "$base" in *[!A-Za-z0-9._+~^-]*)
    fail "unsafe RPM filename: $base" ;;
  esac
  check_rpm_signature "$rpm_file"
done

createrepo_version=$("$createrepo" --version | head -n 1)
tmp=$(mktemp -d "$output.tmp.XXXXXX")
prov_tmp=$(mktemp "$provenance.tmp.XXXXXX")
install -d -m 0755 "$tmp/Packages"
for rpm_file in "$@"; do
  base=$(basename "$rpm_file")
  cp -- "$rpm_file" "$tmp/Packages/$base"
  chmod 0644 "$tmp/Packages/$base"
  touch -h -d "@$epoch" "$tmp/Packages/$base"
done
(
  cd "$tmp"
  "$createrepo" --quiet --no-database --simple-md-filenames --workers=1 \
    --revision="$epoch" --set-timestamp-to-revision \
    --general-compress-type=gz --compress-type=gz .
)
cp -- "$verify/public-key.asc" "$tmp/RPM-GPG-KEY-luma-reatoll-development"
chmod 0644 "$tmp/RPM-GPG-KEY-luma-reatoll-development"
(
  cd "$tmp"
  { find Packages repodata -type f ! -name 'repomd.xml.asc' -print
    printf '%s\n' 'RPM-GPG-KEY-luma-reatoll-development'
  } | LC_ALL=C sort | xargs -r sha256sum
) > "$tmp/SHA256SUMS"

gpg --batch --yes --homedir "$sign_homedir" --local-user "$sign_key" \
  --armor --detach-sign --output "$tmp/repodata/repomd.xml.asc" \
  "$tmp/repodata/repomd.xml"
gpgv --keyring "$verify/public-key.gpg" \
  "$tmp/repodata/repomd.xml.asc" "$tmp/repodata/repomd.xml"
(
  cd "$tmp"
  sha256sum --check --strict --quiet SHA256SUMS
)
for rpm_file in "$tmp"/Packages/*.rpm; do
  check_rpm_signature "$rpm_file"
done
private=$(grep -R -I -l 'BEGIN PGP PRIVATE KEY BLOCK' "$tmp" || true)
[ -z "$private" ] || fail 'private key material detected in repository output'
find "$tmp" -exec touch -h -d "@$epoch" {} +

repomd_sha=$(sha256sum "$tmp/repodata/repomd.xml" | awk '{print $1}')
asc_sha=$(sha256sum "$tmp/repodata/repomd.xml.asc" | awk '{print $1}')
sums_sha=$(sha256sum "$tmp/SHA256SUMS" | awk '{print $1}')
cat > "$prov_tmp" <<EOF
REPOSITORY_FORMAT=1
ARTIFACT_LABEL=r13r7-beta1
SOURCE_DATE_EPOCH=$epoch
CREATEREPO_C_VERSION="$createrepo_version"
PUBLIC_KEY_FINGERPRINT=$primary_fpr
SIGNING_KEY_FINGERPRINT=$sign_key
PACKAGE_COUNT=$package_count
REPOSITORY_SHA256SUMS_SHA256=$sums_sha
REPOMD_XML_SHA256=$repomd_sha
REPOMD_XML_ASC_SHA256=$asc_sha
PHONE_ACCESSED=false
PACKAGE_INSTALLED=false
HARDWARE_GATE_PASSED=false
PUBLICATION_APPROVED=false
EOF
chmod 0644 "$prov_tmp" "$tmp/SHA256SUMS" \
  "$tmp/RPM-GPG-KEY-luma-reatoll-development"
mv -- "$tmp" "$output"
tmp=
mv -- "$prov_tmp" "$provenance"
prov_tmp=
printf 'Device repository: %s (%d packages)\n' "$output" "$package_count"
printf 'Primary key fingerprint: %s\n' "$primary_fpr"
printf 'Signing key fingerprint: %s\n' "$sign_key"
