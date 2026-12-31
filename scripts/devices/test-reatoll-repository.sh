#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Disposable functional test for build-reatoll-repository.sh. Generates an
# ephemeral key and two noarch test RPMs, then checks reproducibility, detached
# signature verification, tamper/unsigned rejection and dnf5 install, update,
# downgrade and remove transactions. This is not an rpm-ostree deployment or
# phone fresh-install test and never accesses a phone or a production key.
#
# usage: test-reatoll-repository.sh --builder PATH --createrepo-c PATH [--keep]
set -euo pipefail
umask 077
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1767225600 ZERO_AR_DATE=1

fail() { printf 'test-reatoll-repository: %s\n' "$*" >&2; exit 1; }
usage() { sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2; }
builder= createrepo= keep=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --builder|--createrepo-c)
      [ "$#" -ge 2 ] || usage
      if [ "$1" = --builder ]; then builder=$2; else createrepo=$2; fi
      shift 2
      ;;
    --keep) keep=1; shift ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done
[ -n "$builder" ] && [ -n "$createrepo" ] || usage
builder=$(realpath -e "$builder")
createrepo=$(realpath -e "$createrepo")
for command in rpm rpmbuild rpmsign rpmkeys gpg gpgv gpgconf dnf5 diff find awk \
  sha256sum; do
  command -v "$command" >/dev/null 2>&1 || fail "missing command: $command"
done
[ -x "$builder" ] && [ -x "$createrepo" ] || fail 'builder and createrepo_c must be executable'

work=$(mktemp -d /tmp/reatoll-repository-test.XXXXXX)
gnupg=$work/gnupg
cleanup() {
  gpgconf --homedir "$gnupg" --kill gpg-agent >/dev/null 2>&1 || true
  if [ "$keep" -eq 1 ]; then
    printf 'Disposable test directory retained: %s\n' "$work"
  else
    rm -rf -- "$work"
  fi
}
trap cleanup EXIT

install -d -m 0700 "$gnupg"
export GNUPGHOME=$gnupg
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-generate-key 'Reatoll Repository Test <reatoll-repo-test@example.invalid>' \
  rsa2048 cert never
primary_fpr=$(gpg --batch --homedir "$gnupg" --list-keys --with-colons | \
  awk -F: '$1 == "fpr" {print $10; exit}')
[ -n "$primary_fpr" ] || fail 'ephemeral primary key generation produced no fingerprint'
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-add-key "$primary_fpr" rsa2048 sign never
signing_fpr=$(gpg --batch --homedir "$gnupg" --list-keys --with-colons | \
  awk -F: '$1 == "sub" {subkey=1; next} subkey && $1 == "fpr" {print $10; exit}')
[ -n "$signing_fpr" ] || fail 'ephemeral signing subkey generation produced no fingerprint'
gpg --batch --homedir "$gnupg" --armor --export "$primary_fpr" > "$work/public.asc"
gpg --batch --yes --dearmor --output "$work/public.gpg" "$work/public.asc"

make_rpm() {
  local version=$1 top rpm_file
  top=$work/rpmbuild-$version
  mkdir -p "$top/BUILD" "$top/BUILDROOT" "$top/RPMS" "$top/SOURCES" \
    "$top/SPECS" "$top/SRPMS"
  cat > "$top/SPECS/luma-reatoll-repo-test.spec" <<EOF
Name: luma-reatoll-repo-test
Version: $version
Release: 1
Summary: Disposable reatoll repository test package
License: Apache-2.0
BuildArch: noarch
%global debug_package %{nil}

%description
Disposable test package; never published.

%prep
:
%build
:
%install
mkdir -p %{buildroot}/usr/share/luma-reatoll-repo-test
printf '%s\n' '$version' > %{buildroot}/usr/share/luma-reatoll-repo-test/version

%files
/usr/share/luma-reatoll-repo-test/version
EOF
  if ! rpmbuild --define "_topdir $top" --define 'debug_package %{nil}' \
    -bb "$top/SPECS/luma-reatoll-repo-test.spec" > "$work/rpmbuild-$version.log" 2>&1; then
    cat "$work/rpmbuild-$version.log" >&2
    fail "rpmbuild failed for $version"
  fi
  rpm_file=$(find "$top/RPMS" -type f -name '*.rpm' -print)
  [ "$(printf '%s\n' "$rpm_file" | wc -l)" -eq 1 ] || \
    fail "expected one test RPM for $version"
  cp -- "$rpm_file" "$work/luma-reatoll-repo-test-$version.rpm"
}
make_rpm 1.0
make_rpm 1.1

mkdir -p "$work/signed" "$work/input-v1" "$work/input-v2" "$work/input-unsigned"
for version in 1.0 1.1; do
  rpm_file=$work/luma-reatoll-repo-test-$version.rpm
  cp -- "$rpm_file" "$work/signed/luma-reatoll-repo-test-$version.rpm"
  if ! rpmsign --define "_gpg_path $gnupg" --define "_gpg_name $primary_fpr" \
    --addsign "$work/signed/luma-reatoll-repo-test-$version.rpm" \
    > "$work/rpmsign-$version.log" 2>&1; then
    cat "$work/rpmsign-$version.log" >&2
    fail "rpmsign failed for $version"
  fi
done
cp -- "$work/signed/luma-reatoll-repo-test-1.0.rpm" "$work/input-v1/"
cp -- "$work/signed/luma-reatoll-repo-test-1.1.rpm" "$work/input-v2/"
cp -- "$work/luma-reatoll-repo-test-1.0.rpm" "$work/input-unsigned/luma-reatoll-repo-test-1.0.rpm"

build_repo() {
  local input=$1 output=$2 provenance=$3
  "$builder" --input "$input" --output "$output" --epoch 1767225600 \
    --public-key "$work/public.asc" --sign-homedir "$gnupg" --sign-key "$signing_fpr" \
    --provenance "$provenance" --createrepo-c "$createrepo" >/dev/null
}
build_repo "$work/input-v1" "$work/repo-v1" "$work/repo-v1.env"
build_repo "$work/input-v2" "$work/repo-v2-a" "$work/repo-v2-a.env"
build_repo "$work/input-v2" "$work/repo-v2-b" "$work/repo-v2-b.env"
diff -qr --exclude='repomd.xml.asc' "$work/repo-v2-a" "$work/repo-v2-b"
grep -v '^REPOMD_XML_ASC_SHA256=' "$work/repo-v2-a.env" > "$work/a.normalized"
grep -v '^REPOMD_XML_ASC_SHA256=' "$work/repo-v2-b.env" > "$work/b.normalized"
diff -u "$work/a.normalized" "$work/b.normalized"
printf 'PASS: independent repository builds are byte-identical except detached signatures\n'

gpgv --keyring "$work/public.gpg" \
  "$work/repo-v2-a/repodata/repomd.xml.asc" "$work/repo-v2-a/repodata/repomd.xml"
cp -a "$work/repo-v2-a" "$work/repo-tampered"
printf '\n' >> "$work/repo-tampered/repodata/repomd.xml"
if gpgv --keyring "$work/public.gpg" \
  "$work/repo-tampered/repodata/repomd.xml.asc" \
  "$work/repo-tampered/repodata/repomd.xml" >/dev/null 2>&1; then
  fail 'tampered repomd.xml unexpectedly verified'
fi
if build_repo "$work/input-unsigned" "$work/repo-unsigned" "$work/repo-unsigned.env"; then
  fail 'unsigned RPM input unexpectedly passed'
fi
[ ! -e "$work/repo-unsigned" ] || fail 'unsigned failure left repository output'
printf 'PASS: detached signature, tamper rejection and unsigned-RPM rejection\n'

make_repo_dir() {
  local version=$1 repository=$2 dir
  dir=$work/repos-v$version
  mkdir -p "$dir"
  cat > "$dir/reatoll-test.repo" <<EOF
[reatoll-test]
name=Disposable reatoll test v$version
baseurl=file://$work/$repository
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=file://$work/public.asc
EOF
}
make_repo_dir 1 repo-v1
make_repo_dir 2 repo-v2-a
root=$work/installroot
mkdir -p "$root" "$work/persist" "$work/log" "$work/repos-v1-cache" "$work/repos-v2-cache"
rpm --root "$root" --initdb
rpm --root "$root" --import "$work/public.asc"

dnf_repo() {
  local repos=$1 cache
  cache=$work/$(basename "$repos")-cache
  shift
  dnf5 -y --installroot="$root" --releasever=44 \
    --setopt=reposdir="$repos" --setopt=cachedir="$cache" \
    --setopt=persistdir="$work/persist" --setopt=logdir="$work/log" \
    --setopt=install_weak_deps=False "$@"
}
version_file=$root/usr/share/luma-reatoll-repo-test/version

dnf_repo "$work/repos-v1" install luma-reatoll-repo-test
[ "$(cat "$version_file")" = 1.0 ] || fail 'install did not deliver version 1.0'
dnf_repo "$work/repos-v2" upgrade luma-reatoll-repo-test
[ "$(cat "$version_file")" = 1.1 ] || fail 'update did not deliver version 1.1'
dnf_repo "$work/repos-v1" downgrade luma-reatoll-repo-test
[ "$(cat "$version_file")" = 1.0 ] || fail 'downgrade did not restore version 1.0'
dnf_repo "$work/repos-v1" remove luma-reatoll-repo-test
[ ! -e "$version_file" ] || fail 'remove left the test payload behind'
printf 'PASS: disposable dnf5 install, update, downgrade and remove transactions\n'
printf 'DISPOSABLE_RPM_TRANSACTIONS_PASS=true\n'
printf 'RPM_OSTREE_DEPLOYMENT_ROLLBACK_TESTED=false\n'
printf 'PHONE_ACCESSED=false\n'
printf 'PACKAGE_INSTALLED_ON_PHONE=false\n'
printf 'HARDWARE_GATE_PASSED=false\n'
