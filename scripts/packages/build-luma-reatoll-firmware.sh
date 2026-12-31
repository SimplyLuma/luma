#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Verify the Realme 6 Pro (reatoll) firmware inputs against the in-tree
# devices/realme/reatoll/firmware.manifest and package them as the
# reatoll-firmware.tar source consumed by luma-reatoll-firmware.spec.
#
# Every packaged file is a stock vendor blob. Nothing in this package is
# source-built or a source-built replacement. This script fails closed on
# missing, extra, symlinked, escaped or hash-mismatched inputs, rejects
# reference/.incoming-* paths, never accesses a phone, never installs a
# package and never commits firmware binaries or archives.

set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
manifest=$repo_root/devices/realme/reatoll/firmware.manifest
spec_file=$repo_root/packaging/rpm/luma-reatoll-firmware.spec
input_dir=
output_dir=${OUTPUT_DIR:-$repo_root/build/mobile/reatoll/firmware}
manifest_only=false
dry_run=false

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

usage() {
  printf 'usage: %s --inputs FIRMWARE_ROOT [--output DIR] [--manifest-only|--dry-run]\n' "$0"
  printf '  --inputs DIR       local directory holding the 12 firmware files\n'
  printf '  --output DIR       new output directory (default: repo build tree)\n'
  printf '  --manifest-only    verify inputs/tarball and write metadata without rpmbuild\n'
  printf '  --dry-run          verify inputs/tarball in a temp dir and write nothing\n'
  printf 'environment: OUTPUT_DIR=/path/to/new/output\n'
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --inputs)
      [ "$#" -ge 2 ] || die '--inputs needs a directory'
      input_dir=$2
      shift 2
      ;;
    --output)
      [ "$#" -ge 2 ] || die '--output needs a directory'
      output_dir=$2
      shift 2
      ;;
    --manifest-only)
      manifest_only=true
      shift
      ;;
    --dry-run)
      dry_run=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      die "unknown argument: $1"
      ;;
  esac
done

[ -n "$input_dir" ] || {
  usage >&2
  die '--inputs is required'
}
[ -f "$manifest" ] || die "missing firmware manifest: $manifest"
[ -f "$spec_file" ] || die "missing package spec: $spec_file"

for command in bash chmod cp diff dirname find install mktemp python3 rm sha256sum sort tar wc; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done

if [ "$manifest_only" = false ] && [ "$dry_run" = false ]; then
  for command in cpio rpm rpm2cpio rpmbuild; do
    command -v "$command" >/dev/null || die "missing build command: $command"
  done
fi

if [ "$dry_run" = false ] && [ -e "$output_dir" ]; then
  die "refusing to replace existing output: $output_dir"
fi

build_root=$(mktemp -d "${TMPDIR:-/tmp}/luma-reatoll-firmware-build.XXXXXXXX")
cleanup() {
  rm -rf -- "$build_root"
}
trap cleanup EXIT

sha256_file() {
  local digest_file="$build_root/.sha256.$(basename "$1").$$"
  sha256sum -- "$1" > "$digest_file"
  local digest
  read -r digest _ < "$digest_file"
  rm -f -- "$digest_file"
  printf '%s\n' "$digest"
}

[ -d "$input_dir" ] || die "missing --inputs directory: $input_dir"

# Validate the inputs tree, parse firmware.manifest dynamically and write
# the classification table, expected hash list and path list into the temp
# build root. Any failure aborts before an output directory is created.
python3 -B - "$input_dir" "$manifest" "$repo_root" "$build_root" <<'PY'
import hashlib
import os
import re
import stat
import sys
from pathlib import Path, PurePosixPath

raw_inputs, manifest_path, repo_root, work_dir = sys.argv[1:5]

EXPECTED = [
    "novatek_nt36672c_jdi_fw.bin",
    "qcom/a630_gmu.bin",
    "qcom/a630_sqe.fw",
    "qcom/sm7125/reatoll/goodixfp.b00",
    "qcom/sm7125/reatoll/goodixfp.b01",
    "qcom/sm7125/reatoll/goodixfp.b02",
    "qcom/sm7125/reatoll/goodixfp.b03",
    "qcom/sm7125/reatoll/goodixfp.b04",
    "qcom/sm7125/reatoll/goodixfp.b05",
    "qcom/sm7125/reatoll/goodixfp.b06",
    "qcom/sm7125/reatoll/goodixfp.b07",
    "qcom/sm7125/reatoll/goodixfp.mdt",
]
EXPECTED_SET = set(EXPECTED)
ALLOWED_DIRS = {"qcom", "qcom/sm7125", "qcom/sm7125/reatoll"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

errors = []


def fail(message):
    errors.append(message)


def inside_forbidden_incoming(path):
    parts = Path(path).parts
    for index in range(len(parts) - 1):
        if parts[index] == "reference" and parts[index + 1].startswith(".incoming-"):
            return True
    return False


def classify(relative):
    if relative.startswith("qcom/sm7125/reatoll/goodixfp."):
        return (
            "QSEE/TZ signed Goodix GF3626 TA; stock vendor blob; "
            "not source-built"
        )
    if relative == "novatek_nt36672c_jdi_fw.bin":
        return (
            "proprietary Novatek NT36672C touch MCU firmware; stock vendor "
            "blob; not source-built"
        )
    if relative in ("qcom/a630_gmu.bin", "qcom/a630_sqe.fw"):
        return (
            "Adreno 618 GMU/SQE microcode; stock-identical copy pending "
            "functional replacement hardware test; stock vendor blob; "
            "not source-built"
        )
    raise AssertionError(relative)


input_abs = os.path.abspath(raw_inputs)
input_real = os.path.realpath(input_abs)
if inside_forbidden_incoming(input_abs) or inside_forbidden_incoming(input_real):
    print(
        "error: --inputs must not resolve inside reference/.incoming-*: "
        f"{raw_inputs}",
        file=sys.stderr,
    )
    sys.exit(1)

if not os.path.isdir(input_abs):
    print(f"error: --inputs is not a directory: {raw_inputs}", file=sys.stderr)
    sys.exit(1)

# Parse firmware.manifest dynamically: never hardcode firmware digests.
try:
    manifest_bytes = Path(manifest_path).read_bytes()
    manifest_text = manifest_bytes.decode("utf-8")
except (OSError, UnicodeDecodeError) as exc:
    print(f"error: cannot read firmware manifest {manifest_path}: {exc}", file=sys.stderr)
    sys.exit(1)

lines = manifest_text.splitlines()
manifest_rows = {}
file_count = 0
if not lines:
    fail("firmware manifest is empty")
else:
    header = lines[0].split("\t")
    if (
        len(header) != 5
        or header[0] != "H"
        or not header[1].isdigit()
        or header[2:] != ["-", "-", "-"]
    ):
        fail("firmware manifest first line is not H<TAB><count><TAB>-<TAB>-<TAB>-")
    declared_count = int(header[1]) if len(header) > 1 and header[1].isdigit() else -1
    seen_paths = set()
    for lineno, line in enumerate(lines[1:], start=2):
        fields = line.split("\t")
        if len(fields) != 5:
            fail(f"firmware manifest line {lineno}: expected 5 tab-separated fields")
            continue
        kind, mode, digest, relative, target = fields
        pure = PurePosixPath(relative)
        if (
            not relative
            or relative.startswith("/")
            or ".." in pure.parts
            or relative in seen_paths
        ):
            fail(f"firmware manifest line {lineno}: unsafe or duplicate path {relative!r}")
            continue
        seen_paths.add(relative)
        if kind == "F":
            if mode != "644" or not SHA256_RE.fullmatch(digest) or target != "-":
                fail(f"firmware manifest line {lineno}: malformed F row for {relative}")
                continue
            file_count += 1
            manifest_rows[relative] = digest
        elif kind == "D":
            if mode != "755" or digest != "-" or target != "-":
                fail(f"firmware manifest line {lineno}: malformed D row for {relative}")
        elif kind == "L":
            if mode != "777" or digest != "-" or not target or target.startswith("/"):
                fail(f"firmware manifest line {lineno}: malformed L row for {relative}")
        else:
            fail(f"firmware manifest line {lineno}: unknown row type {kind!r}")
    if declared_count != file_count:
        fail(
            f"firmware manifest header declares {declared_count} files, "
            f"parsed {file_count} F rows"
        )

for relative in EXPECTED:
    if relative not in manifest_rows:
        fail(f"firmware manifest is missing required F row: {relative}")

# Walk --inputs without following symlinks. Only the exact expected regular
# files and their parent directories are allowed.
present_regular = set()


def scan(directory, prefix):
    try:
        entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
    except OSError as exc:
        fail(f"cannot scan --inputs/{prefix or '.'}: {exc}")
        return
    for entry in entries:
        relative = f"{prefix}/{entry.name}" if prefix else entry.name
        if entry.is_symlink():
            target = os.path.realpath(entry.path)
            try:
                inside = os.path.commonpath([input_real, target]) == input_real
            except ValueError:
                inside = False
            if not inside:
                fail(f"symlink escapes --inputs: {relative}")
            else:
                fail(f"symlink is not allowed in --inputs: {relative}")
            continue
        if entry.is_dir(follow_symlinks=False):
            if relative not in ALLOWED_DIRS:
                fail(f"unexpected directory in --inputs: {relative}")
                continue
            scan(entry.path, relative)
        elif entry.is_file(follow_symlinks=False):
            present_regular.add(relative)
            if relative not in EXPECTED_SET:
                fail(f"unexpected file in --inputs: {relative}")
        else:
            fail(f"unsupported entry in --inputs: {relative}")


scan(input_abs, "")

digests = {}
sizes = {}
for relative in EXPECTED:
    if relative not in present_regular:
        fail(f"missing required firmware file: {relative}")
        continue
    path = os.path.join(input_abs, relative)
    try:
        mode = os.lstat(path).st_mode
        if not stat.S_ISREG(mode):
            fail(f"expected regular firmware file: {relative}")
            continue
        hasher = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                hasher.update(chunk)
        actual = hasher.hexdigest()
        sizes[relative] = os.path.getsize(path)
    except OSError as exc:
        fail(f"cannot read firmware file {relative}: {exc}")
        continue
    digests[relative] = actual
    expected = manifest_rows.get(relative)
    if expected is not None and actual != expected:
        fail(
            f"SHA-256 mismatch for {relative}: "
            f"manifest {expected}, inputs {actual}"
        )

if errors:
    for message in errors:
        print(f"error: {message}", file=sys.stderr)
    sys.exit(1)

classification_path = os.path.join(work_dir, "firmware-classification.tsv")
with open(classification_path, "w", encoding="utf-8", newline="\n") as handle:
    handle.write("path\tclassification\tsource_built\tsha256\tbytes\treason\n")
    for relative in sorted(EXPECTED):
        handle.write(
            f"{relative}\tstock_vendor_blob\tfalse\t{digests[relative]}\t"
            f"{sizes[relative]}\t{classify(relative)}\n"
        )

with open(
    os.path.join(work_dir, "expected-usr.sha256"), "w", encoding="utf-8", newline="\n"
) as handle:
    for relative in sorted(EXPECTED):
        handle.write(f"{digests[relative]}  usr/lib/firmware/{relative}\n")

with open(os.path.join(work_dir, "paths.txt"), "w", encoding="utf-8", newline="\n") as handle:
    for relative in sorted(EXPECTED):
        handle.write(f"{relative}\n")
PY

manifest_sha256=$(sha256_file "$manifest")
spec_sha256=$(sha256_file "$spec_file")

staging=$build_root/staging
install -d -m 0700 "$staging/usr/lib/firmware"
while IFS= read -r relative; do
  [ -n "$relative" ] || continue
  install -D -m 0644 "$input_dir/$relative" \
    "$staging/usr/lib/firmware/$relative"
done < "$build_root/paths.txt"

find "$staging" -type f -printf '%P\n' | LC_ALL=C sort > "$build_root/staging-files.list"
find "$staging" -type l -print -quit > "$build_root/staging-links.list"
[ ! -s "$build_root/staging-links.list" ] || die 'unexpected symlink in staging tree'
[ "$(wc -l < "$build_root/staging-files.list")" -eq 12 ] ||
  die 'staging tree must contain exactly 12 regular files'

expected_usr_list=$build_root/expected-usr.list
while IFS= read -r relative; do
  [ -n "$relative" ] || continue
  printf 'usr/lib/firmware/%s\n' "$relative"
done < "$build_root/paths.txt" | LC_ALL=C sort > "$expected_usr_list"
diff -u "$expected_usr_list" "$build_root/staging-files.list" ||
  die 'staging payload differs from the expected 12 firmware files'

# Deterministic tar metadata: stable order, owner/group 0, epoch mtime, and
# no generated Python cache entries.
tar_path=$build_root/reatoll-firmware.tar
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime='@0' \
  --exclude='__pycache__' --exclude='*.pyc' \
  -C "$staging" -cf "$tar_path" usr

# Verify the assembled tarball itself: exact file set, no symlinks, exact
# manifest digests. This runs in both manifest-only/dry-run and full builds.
verify_dir=$build_root/tar-verify
install -d -m 0700 "$verify_dir"
tar --no-same-owner --no-same-permissions -xf "$tar_path" -C "$verify_dir"
[ -z "$(find "$verify_dir" -type l -print -quit)" ] ||
  die 'tarball contains an unexpected symlink'
find "$verify_dir" -type f -printf '%P\n' | LC_ALL=C sort > "$build_root/tar-files.list"
diff -u "$expected_usr_list" "$build_root/tar-files.list" ||
  die 'tarball payload differs from the expected 12 firmware files'
(cd "$verify_dir" && sha256sum --check --strict --quiet "$build_root/expected-usr.sha256")
tar_sha256=$(sha256_file "$tar_path")
classification_sha256=$(sha256_file "$build_root/firmware-classification.tsv")

if [ "$dry_run" = true ]; then
  printf 'Dry run verified 12 stock vendor firmware blobs and reatoll-firmware.tar\n'
  printf 'SOURCE_BUILT_REPLACEMENTS_PACKAGED=false\n'
  printf 'FIRMWARE_CLASSIFICATION=stock_vendor_blob\n'
  printf 'INPUT_FILE_COUNT=12\n'
  printf 'MANIFEST_SHA256=%s\n' "$manifest_sha256"
  printf 'SPEC_SHA256=%s\n' "$spec_sha256"
  printf 'TARBALL_SHA256=%s\n' "$tar_sha256"
  printf 'No output was written; no phone was accessed; no package was installed.\n'
  exit 0
fi

if [ "$manifest_only" = true ]; then
  install -d -m 0700 "$output_dir"
  install -m 0600 "$tar_path" "$output_dir/reatoll-firmware.tar"
  install -m 0600 "$build_root/firmware-classification.tsv" \
    "$output_dir/firmware-classification.tsv"
  {
    printf 'LUMA_REATOLL_FIRMWARE_BUILD_VERSION=1\n'
    printf 'PACKAGE=luma-reatoll-firmware\n'
    printf 'BUILD_MODE=manifest-only\n'
    printf 'RPMBUILD_PERFORMED=false\n'
    printf 'SOURCE_BUILT_REPLACEMENTS_PACKAGED=false\n'
    printf 'FIRMWARE_CLASSIFICATION=stock_vendor_blob\n'
    printf 'STOCK_VENDOR_BLOB_COUNT=12\n'
    printf 'SOURCE_BUILT_FILE_COUNT=0\n'
    printf 'INPUT_FILE_COUNT=12\n'
    printf 'INPUT_FILE_SET_VERIFIED=true\n'
    printf 'MANIFEST_SHA256=%s\n' "$manifest_sha256"
    printf 'SPEC_SHA256=%s\n' "$spec_sha256"
    printf 'TARBALL_FILENAME=reatoll-firmware.tar\n'
    printf 'TARBALL_SHA256=%s\n' "$tar_sha256"
    printf 'TARBALL_VERIFIED=true\n'
    printf 'FIRMWARE_CLASSIFICATION_SHA256=%s\n' "$classification_sha256"
    printf 'FIRMWARE_BINARIES_COMMITTED=false\n'
    printf 'PHONE_ACCESSED=false\n'
    printf 'PACKAGE_INSTALLED=false\n'
    printf 'HARDWARE_GATE_PASSED=false\n'
  } > "$output_dir/manifest.env"
  chmod 0600 "$output_dir/manifest.env"
  printf 'Verified and classified 12 stock vendor firmware blobs (not source-built): %s\n' \
    "$output_dir"
  printf 'Manifest-only mode did not run rpmbuild, access a phone or install a package.\n'
  exit 0
fi

# Full rpmbuild path. Requires rpmbuild and never touches chroots or phones.
for command in cpio rpm rpm2cpio rpmbuild; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
install -m 0600 "$tar_path" "$topdir/SOURCES/reatoll-firmware.tar"
install -m 0644 "$spec_file" "$topdir/SPECS/luma-reatoll-firmware.spec"
install -m 0600 "$tar_path" "$output_dir/reatoll-firmware.tar"
install -m 0600 "$build_root/firmware-classification.tsv" \
  "$output_dir/firmware-classification.tsv"
install -d -m 0700 "$build_root/rpmbuild-build" "$build_root/rpmbuild-buildroot"

rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $build_root/rpmbuild-build" \
  --define "_buildrootdir $build_root/rpmbuild-buildroot" \
  "$topdir/SPECS/luma-reatoll-firmware.spec"

rpm_path=$(find "$topdir/RPMS/noarch" -maxdepth 1 -type f \
  -name 'luma-reatoll-firmware-*.noarch.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f \
  -name 'luma-reatoll-firmware-*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected noarch RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'

payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
(cd "$payload_dir" && sha256sum --check --strict --quiet "$build_root/expected-usr.sha256")
find "$payload_dir" -type f -printf '%P\n' | LC_ALL=C sort > "$build_root/payload-files.list"
diff -u "$expected_usr_list" "$build_root/payload-files.list" ||
  die 'packaged payload differs from the expected 12 firmware files'
{
  for suffix in b00 b01 b02 b03 b04 b05 b06 b07 mdt; do
    printf 'usr/lib/firmware/goodixfp.%s -> qcom/sm7125/reatoll/goodixfp.%s\n' \
      "$suffix" "$suffix"
  done
} | LC_ALL=C sort > "$build_root/expected-links.list"
find "$payload_dir" -type l -printf '%P -> %l\n' | LC_ALL=C sort > "$build_root/payload-links.list"
diff -u "$build_root/expected-links.list" "$build_root/payload-links.list" ||
  die 'packaged fingerprint symlinks differ from the spec payload'

rpm_sha256=$(sha256_file "$rpm_path")
srpm_sha256=$(sha256_file "$srpm_path")
{
  printf 'LUMA_REATOLL_FIRMWARE_BUILD_VERSION=1\n'
  printf 'PACKAGE=luma-reatoll-firmware\n'
  printf 'BUILD_MODE=rpmbuild\n'
  printf 'RPMBUILD_PERFORMED=true\n'
  printf 'SOURCE_BUILT_REPLACEMENTS_PACKAGED=false\n'
  printf 'FIRMWARE_CLASSIFICATION=stock_vendor_blob\n'
  printf 'STOCK_VENDOR_BLOB_COUNT=12\n'
  printf 'SOURCE_BUILT_FILE_COUNT=0\n'
  printf 'INPUT_FILE_COUNT=12\n'
  printf 'INPUT_FILE_SET_VERIFIED=true\n'
  printf 'MANIFEST_SHA256=%s\n' "$manifest_sha256"
  printf 'SPEC_SHA256=%s\n' "$spec_sha256"
  printf 'TARBALL_FILENAME=reatoll-firmware.tar\n'
  printf 'TARBALL_SHA256=%s\n' "$tar_sha256"
  printf 'TARBALL_VERIFIED=true\n'
  printf 'FIRMWARE_CLASSIFICATION_SHA256=%s\n' "$classification_sha256"
  printf 'RPM_FILENAME=%s\n' "${rpm_path##*/}"
  printf 'RPM_SHA256=%s\n' "$rpm_sha256"
  printf 'SRPM_FILENAME=%s\n' "${srpm_path##*/}"
  printf 'SRPM_SHA256=%s\n' "$srpm_sha256"
  printf 'PACKAGED_PAYLOAD_VERIFIED=true\n'
  printf 'FIRMWARE_BINARIES_COMMITTED=false\n'
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
  printf 'HARDWARE_GATE_PASSED=false\n'
} > "$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"
printf 'Built luma-reatoll-firmware from 12 verified stock vendor firmware blobs: %s\n' "$rpm_path"
printf 'No packaged file is source-built; no phone was accessed; package installation remains unauthorized.\n'
