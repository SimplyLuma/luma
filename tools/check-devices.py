#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Validate every device under devices/ and every SoC family under socs/.

A device directory holds exactly: device.toml, boot.toml, firmware.manifest,
INSTALL.md and tests/, plus an optional SUPPORT.md (hardware support matrix). Manifests are checked against their JSON Schemas, the
firmware manifest and initramfs sources against the hashes device.toml records, and the whole tree
against the rules that keep it public: text only, no firmware blobs, no IMEI
or ICCID values, and an owner in .github/CODEOWNERS for every directory.
Kernels follow docs/kernel.md: a device points at a SimplyLuma/linux tag, and
kernel patches stay out of this repository.
src/ and packaging/ hold source only: no ELF files, modules, packages, archives
or images, found by name and by magic bytes. Each device's own tests then run.

Usage:  tools/check-devices.py [--root DIR] [--no-tests]
Exit:   0 valid, 1 invalid, 2 could not run.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path, PurePosixPath

try:
    import jsonschema
except ImportError:  # pragma: no cover - reported as exit 2
    jsonschema = None

DEVICE_FILES = {"device.toml", "boot.toml", "firmware.manifest", "INSTALL.md", "tests"}
DEVICE_OPTIONAL = {"SUPPORT.md"}
SOC_FILES = {"soc.toml"}
SCHEMA_FILES = {"device.schema.json", "boot.schema.json", "soc.schema.json"}
MAX_FILE_BYTES = 512 * 1024
BLOB_SUFFIXES = {
    ".bin", ".b00", ".mbn", ".mdt", ".elf", ".img", ".fw", ".hex", ".dtb", ".dtbo",
    ".ko", ".so", ".zst", ".xz", ".gz", ".zip", ".tar", ".apk", ".rpm", ".deb",
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".minisign", ".gpg", ".asc",
}
# Commas appear in device-tree-compatible firmware names (brcmfmac43455-sdio.raspberrypi,5-model-b.txt).
MANIFEST_PATH = re.compile(r"^[A-Za-z0-9_+-][A-Za-z0-9_.,/+-]*$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
DIGITS = re.compile(r"(?<![0-9A-Za-z])[0-9]{15,20}(?![0-9A-Za-z])")
REQUIRED_ENFORCING = "enforcing=1"
# docs/kernel.md, "Transition": these devices keep the kernel they had until
# they move to the Luma base. Every other device points at a SimplyLuma/linux tag.
TRANSITIONAL_KERNELS = {"fairphone/fp6", "microsoft/sp12in", "raspberrypi/rpi5"}
# Kernel patch directories from before docs/kernel.md. New kernel work is a
# pull request to SimplyLuma/linux, not a patches/linux-* directory.
LEGACY_KERNEL_PATCH_DIRS = {
    "linux-android-container", "linux-milos", "linux-milos-fingerprint", "linux-milos-nfc",
    "linux-mt6878", "linux-qcomtee-control-v18", "linux-qcomtee-control-v22",
    "linux-qcomtee-control-v23", "linux-qcomtee-control-v24", "linux-qcomtee-control-v25",
    "linux-qseecom", "linux-qseecom-dedicated-heaps", "linux-qseecom-qseelog",
    "linux-qseecom-shmbridge", "linux-qseecom-stock-heaps", "linux-surface-pro12", "linux-zumapro",
}
# docs/devices.md: contributions are source only. These trees must not carry
# build output either; each file is judged by name and by its first bytes.
SOURCE_TREES = ("src", "packaging")
BUILD_OUTPUT_SUFFIXES = {
    ".ko": "kernel module", ".rpm": "RPM", ".deb": "Debian package", ".tar": "archive",
    ".tgz": "archive", ".zip": "archive", ".cpio": "archive", ".img": "disk image",
    ".o": "object file", ".a": "static library", ".pyc": "compiled Python",
}
BUILD_OUTPUT_MAGIC = (
    (0, b"\x7fELF", "ELF binary"),
    (0, b"\xed\xab\xee\xdb", "RPM"),
    (0, b"!<arch>\n", "ar archive or .deb"),
    (0, b"PK\x03\x04", "zip archive"),
    (0, b"PK\x05\x06", "zip archive"),
    (0, b"\x1f\x8b", "gzip data"),
    (0, b"\xfd7zXZ\x00", "xz data"),
    (0, b"\x28\xb5\x2f\xfd", "zstd data"),
    (0, b"BZh", "bzip2 data"),
    (0, b"\x04\x22\x4d\x18", "lz4 data"),
    (0, b"7z\xbc\xaf\x27\x1c", "7z archive"),
    (0, b"070701", "cpio archive"),
    (0, b"070702", "cpio archive"),
    (0, b"070707", "cpio archive"),
    (257, b"ustar", "tar archive"),
    (0, b"ANDROID!", "Android boot image"),
    (0, b"\x3a\xff\x26\xed", "Android sparse image"),
    (0, b"hsqs", "squashfs image"),
    (1024, b"\xe2\xe1\xf5\xe0", "EROFS image"),
    (1080, b"\x53\xef", "ext2/3/4 image"),
    (0, b"\xd0\x0d\xfe\xed", "device tree blob"),
    (0, b"\x00asm", "WebAssembly module"),
    (0, b"\xca\xfe\xba\xbe", "Mach-O or Java class"),
    (0, b"\xfe\xed\xfa\xce", "Mach-O binary"),
    (0, b"\xfe\xed\xfa\xcf", "Mach-O binary"),
    (0, b"\xce\xfa\xed\xfe", "Mach-O binary"),
    (0, b"\xcf\xfa\xed\xfe", "Mach-O binary"),
    (0, b"dex\n", "Android dex"),
)
# Committed files that match a rule above but are not build output. Exact paths
# only; every entry says why it is allowed.
BUILD_OUTPUT_ALLOWED: dict[str, str] = {
    # Gradle wrapper bootstrap jar, committed by Gradle convention so the build
    # starts without a system Gradle; it fetches the distribution pinned by
    # distributionSha256Sum in gradle-wrapper.properties.
    "src/luma-connect-android/gradle/wrapper/gradle-wrapper.jar": "Gradle wrapper",
}
LUMA_KERNEL_REPOSITORY = "https://github.com/SimplyLuma/linux"
KCONFIG_LINE = re.compile(r"CONFIG_[A-Z0-9_]+=.+|# CONFIG_[A-Z0-9_]+ is not set|#( .*)?")


def build_output_kind(name: str, data: bytes) -> str | None:
    """Return what kind of build output a file is, or None for source."""
    lower = PurePosixPath(name).name.lower()
    if ".tar." in lower:
        return "archive"
    kind = BUILD_OUTPUT_SUFFIXES.get(PurePosixPath(lower).suffix)
    if kind:
        return kind
    for offset, magic, kind in BUILD_OUTPUT_MAGIC:
        if data[offset:offset + len(magic)] == magic:
            return kind
    if data[:2] == b"MZ" and len(data) >= 0x40:
        pe = int.from_bytes(data[0x3c:0x40], "little")
        if data[pe:pe + 4] == b"PE\0\0":
            return "Windows executable"
    return None


def luhn_valid(number: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(number)):
        digit = int(char)
        if index % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def looks_like_identifier(number: str) -> str | None:
    """Return a label when a bare digit run could be an IMEI or ICCID."""
    if len(number) == 15 and luhn_valid(number):
        return "IMEI"
    if number.startswith("89") and len(number) in (19, 20):
        return "ICCID"
    return None


class Checker:
    def __init__(self, root: Path):
        self.root = root
        self.errors: list[str] = []
        self.schemas: dict[str, dict] = {}

    def error(self, path: Path | str, message: str) -> None:
        shown = path.relative_to(self.root) if isinstance(path, Path) else path
        self.errors.append(f"{shown}: {message}")

    def load_schema(self, path: Path) -> dict:
        key = str(path)
        if key not in self.schemas:
            schema = json.loads(path.read_text())
            jsonschema.Draft202012Validator.check_schema(schema)
            self.schemas[key] = schema
        return self.schemas[key]

    def validate(self, document: dict, schema_path: Path, where: Path) -> None:
        validator = jsonschema.Draft202012Validator(self.load_schema(schema_path))
        for problem in sorted(validator.iter_errors(document), key=lambda e: list(e.path)):
            location = "/".join(str(part) for part in problem.path) or "(top)"
            self.error(where, f"{location}: {problem.message}")

    def load_toml(self, path: Path) -> dict | None:
        try:
            return tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            self.error(path, f"cannot parse: {exc}")
            return None

    # -- tree-wide rules -------------------------------------------------

    def check_public_tree(self, base: Path) -> None:
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                self.error(path, "symlinks are not allowed")
                continue
            if path.is_dir() or "__pycache__" in path.parts:
                continue
            if path.suffix.lower() in BLOB_SUFFIXES:
                self.error(path, "binary, archive or key file type is not allowed here")
                continue
            data = path.read_bytes()
            if len(data) > MAX_FILE_BYTES:
                self.error(path, f"larger than {MAX_FILE_BYTES} bytes; blobs stay out of git")
                continue
            if b"\0" in data:
                self.error(path, "contains NUL bytes; only text belongs here")
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                self.error(path, "not UTF-8 text")
                continue
            for match in DIGITS.finditer(text):
                label = looks_like_identifier(match.group())
                if label:
                    self.error(path, f"contains a number shaped like an {label}; never commit device identifiers")

    def source_tree_files(self) -> list[str]:
        """Files under SOURCE_TREES that git would commit, or all of them outside git."""
        try:
            listed = subprocess.run(
                ["git", "-C", str(self.root), "ls-files", "-z", "--cached", "--others",
                 "--exclude-standard", "--", *SOURCE_TREES],
                capture_output=True, check=True,
            ).stdout
            if (self.root / ".git").exists():
                return sorted({p for p in listed.decode().split("\0") if p})
        except (OSError, subprocess.CalledProcessError):
            pass
        return sorted(
            p.relative_to(self.root).as_posix()
            for tree in SOURCE_TREES if (self.root / tree).is_dir()
            for p in (self.root / tree).rglob("*") if p.is_file() and not p.is_symlink()
        )

    def check_source_trees(self) -> None:
        for name in self.source_tree_files():
            path = self.root / name
            if name in BUILD_OUTPUT_ALLOWED or not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as handle:
                kind = build_output_kind(name, handle.read(4096))
            if kind:
                self.error(name, f"{kind}: build output does not belong in source (docs/devices.md)")
        for name in BUILD_OUTPUT_ALLOWED:
            if not (self.root / name).is_file() and (self.root / name.split("/")[0]).is_dir():
                self.error(name, "allowlisted in BUILD_OUTPUT_ALLOWED but missing; drop the entry")

    def check_codeowners(self, directories: list[tuple[Path, list[str]]]) -> None:
        codeowners = self.root / ".github" / "CODEOWNERS"
        if not codeowners.is_file():
            self.error(".github/CODEOWNERS", "missing")
            return
        rules: dict[str, set[str]] = {}
        for line in codeowners.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                pattern, *owners = line.split()
                rules[pattern.rstrip("/")] = set(owners)
        for directory, maintainers in directories:
            key = "/" + str(directory.relative_to(self.root))
            owners = rules.get(key)
            if owners is None:
                self.error(".github/CODEOWNERS", f"no entry for {key}/")
            elif not set(maintainers) <= owners:
                self.error(".github/CODEOWNERS", f"{key}/ must list its maintainers {sorted(maintainers)}")

    # -- SoC families ----------------------------------------------------

    def check_socs(self) -> dict[str, dict]:
        socs: dict[str, dict] = {}
        base = self.root / "socs"
        schema = base / "soc.schema.json"
        for vendor in sorted(p for p in base.iterdir() if p.is_dir()):
            for family in sorted(p for p in vendor.iterdir() if p.is_dir()):
                extra = {p.name for p in family.iterdir()} - SOC_FILES
                if extra:
                    self.error(family, f"unexpected entries {sorted(extra)}; a SoC holds only soc.toml")
                document = self.load_toml(family / "soc.toml") if (family / "soc.toml").is_file() else None
                if document is None:
                    self.error(family, "missing soc.toml")
                    continue
                self.validate(document, schema, family / "soc.toml")
                if (document.get("vendor"), document.get("family")) != (vendor.name, family.name):
                    self.error(family / "soc.toml", "vendor/family must match the directory path")
                socs[f"{vendor.name}/{family.name}"] = document
        for stray in sorted(p for p in base.iterdir() if p.is_file() and p.name not in SCHEMA_FILES | {"README.md"}):
            self.error(stray, "unexpected file in socs/")
        return socs

    # -- devices ---------------------------------------------------------

    def check_firmware_manifest(self, device_dir: Path, firmware: dict) -> None:
        path = device_dir / "firmware.manifest"
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != firmware.get("manifest_sha256"):
            self.error(path, "SHA-256 differs from firmware.manifest_sha256 in device.toml")
        lines = data.decode("utf-8", "replace").splitlines()
        if not lines:
            self.error(path, "empty")
            return
        header = lines[0].split("\t")
        if len(header) != 5 or header[0] != "H" or not header[1].isdigit() or header[2:] != ["-", "-", "-"]:
            self.error(path, "first line must be H<TAB><file count><TAB>-<TAB>-<TAB>-")
            return
        seen: set[str] = set()
        files = 0
        for number, line in enumerate(lines[1:], start=2):
            fields = line.split("\t")
            if len(fields) != 5:
                self.error(path, f"line {number}: expected 5 tab-separated fields")
                continue
            kind, mode, digest, relative, target = fields
            pure = PurePosixPath(relative)
            if not MANIFEST_PATH.match(relative) or ".." in pure.parts:
                self.error(path, f"line {number}: unsafe path {relative!r}")
            if relative in seen:
                self.error(path, f"line {number}: duplicate path {relative!r}")
            seen.add(relative)
            if kind == "D":
                ok = mode in ("755",) and digest == "-" and target == "-"
            elif kind == "F":
                ok = mode == "644" and bool(SHA256.match(digest)) and target == "-"
                files += 1
            elif kind == "L":
                resolved = PurePosixPath(*pure.parent.parts, *PurePosixPath(target).parts)
                ok = (mode == "777" and digest == "-" and not target.startswith("/")
                      and MANIFEST_PATH.match(target.replace("../", "")) is not None)
                depth = 0
                for part in resolved.parts:
                    depth += -1 if part == ".." else 1
                    ok = ok and depth >= 0
            else:
                ok = False
            if not ok:
                self.error(path, f"line {number}: malformed {kind!r} row")
        if files != int(header[1]):
            self.error(path, f"header says {header[1]} files but {files} F rows are listed")
        if files != firmware.get("files"):
            self.error(path, f"{files} files listed but device.toml says {firmware.get('files')}")

    def check_kernel_fragments(self, device_dir: Path, kernel: dict) -> None:
        """Config fragments are repository files of Kconfig assignments and comments."""
        where = device_dir / "device.toml"
        for fragment in kernel.get("config_fragments", []):
            path = (self.root / fragment).resolve()
            if not path.is_relative_to(self.root.resolve()) or not path.is_file():
                self.error(where, f"kernel config fragment {fragment} must name a repository file")
                continue
            for number, line in enumerate(path.read_text().splitlines(), 1):
                if line and not KCONFIG_LINE.fullmatch(line):
                    self.error(path, f"line {number} is not a Kconfig assignment or comment")

    def check_kernel_patches(self, device_dir: Path, kernel: dict) -> None:
        """Kernel patches are repository files holding a unified diff."""
        where = device_dir / "device.toml"
        for patch in kernel.get("patches", []):
            path = (self.root / patch).resolve()
            if not path.is_relative_to(self.root.resolve()) or not path.is_file():
                self.error(where, f"kernel patch {patch} must name a repository file")
            elif "\ndiff --git a/" not in path.read_text():
                self.error(path, "has no diff --git section")

    def check_kernel_source(self, device_dir: Path, kernel: dict) -> None:
        source = kernel.get("source_lock")
        if not source:
            return
        where = device_dir / "device.toml"
        path = (self.root / source).resolve()
        if not path.is_relative_to(self.root.resolve()) or not path.is_file():
            self.error(where, "kernel.source_lock must name a repository file")
            return
        try:
            lock = json.loads(path.read_text())
            if lock.get("schema") != "org.projectluma.kernel-source/v1":
                raise ValueError("unknown kernel source schema")
            if lock.get("release") != kernel.get("release"):
                raise ValueError("kernel source release differs from device manifest")
            rpm_pin = kernel.get("rpm_version_release")
            if rpm_pin and rpm_pin.split('-', 1)[0] != lock['release'].split('-', 1)[0]:
                raise ValueError("kernel RPM version differs from kernel ABI")
            if lock.get("device_tree") != kernel.get("dtb"):
                raise ValueError("kernel source device tree differs from device manifest")
            for row in lock["sources"].values():
                if not row["url"].startswith("https://") or not SHA256.fullmatch(row["sha256"]):
                    raise ValueError("kernel archives need HTTPS URLs and SHA-256 pins")
            for row in lock["patches"]:
                if not SHA256.fullmatch(row["sha256"]):
                    raise ValueError("kernel patches need SHA-256 pins")
                relative = PurePosixPath(row["path"])
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError("unsafe kernel patch path")
                if row["source"] == "repository":
                    patch = (self.root / row["path"]).resolve()
                    if not patch.is_relative_to(self.root.resolve()) or not patch.is_file():
                        raise ValueError("kernel patch is missing")
                    if hashlib.sha256(patch.read_bytes()).hexdigest() != row["sha256"]:
                        raise ValueError("kernel patch differs from its SHA-256 pin")
                elif row["source"] not in lock["sources"]:
                    raise ValueError("unknown kernel patch source")
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.error(where, f"invalid kernel source lock: {exc}")

    def check_kernel_policy(self, device_dir: Path, key: str, device: dict, soc: dict | None) -> None:
        """docs/kernel.md: one Luma kernel; vendor or source-locked kernels stay experimental."""
        kernel = device.get("kernel", {})
        where = device_dir / "device.toml"
        codename = device.get("codename", device_dir.name)
        if kernel.get("source_lock") and device.get("tier") != "experimental":
            self.error(where, "a source-locked kernel is not on the Luma base; the tier stays 'experimental'")
        tag = kernel.get("tag", "")
        prefixes = ("luma-kernel-", f"luma-{codename}-") if key in TRANSITIONAL_KERNELS else ("luma-kernel-",)
        if tag and not tag.startswith(prefixes):
            self.error(where, "kernel.tag must start with " + " or ".join(repr(p) for p in prefixes))
        if key in TRANSITIONAL_KERNELS:
            return
        if kernel.get("source_lock") or kernel.get("patches"):
            self.error(where, "kernel must be a SimplyLuma/linux tag; source locks and kernel patches "
                              "in this repository are refused (docs/kernel.md)")
        if tag and (soc or {}).get("kernel", {}).get("repository") != LUMA_KERNEL_REPOSITORY:
            self.error(where, f"the SoC's kernel.repository must be {LUMA_KERNEL_REPOSITORY}")

    def check_kernel_patch_dirs(self) -> None:
        base = self.root / "patches"
        if not base.is_dir():
            return
        for path in sorted(p for p in base.iterdir() if p.is_dir() and p.name.startswith("linux-")):
            if path.name not in LEGACY_KERNEL_PATCH_DIRS:
                self.error(path, "kernel patches go to SimplyLuma/linux as commits (docs/kernel.md)")

    def check_distribution_kernel(self, device_dir: Path, kernel: dict, soc: dict | None) -> None:
        """A distribution kernel's release must be exactly its package NEVR on the SoC's architecture."""
        if not kernel.get("distribution"):
            return
        nevr = kernel.get("nevr", "")
        arch = (soc or {}).get("arch", "")
        expected = nevr.removeprefix("kernel-") + "." + arch
        if not nevr.startswith("kernel-") or kernel.get("release") != expected:
            self.error(device_dir / "device.toml",
                       f"kernel.release must be {expected!r}: the NEVR {nevr!r} on {arch or 'the SoC architecture'}")

    def check_initramfs(self, device_dir: Path, initramfs: dict | None) -> None:
        """Repository files the boot image's initramfs is built from must exist as recorded."""
        if not initramfs:
            return
        where = device_dir / "device.toml"
        script = initramfs.get("init_functions")
        if script:
            path = self.root / script
            if not path.is_file():
                self.error(where, f"initramfs.init_functions {script!r} does not exist")
            elif hashlib.sha256(path.read_bytes()).hexdigest() != initramfs.get("init_functions_sha256"):
                self.error(where, f"{script} differs from initramfs.init_functions_sha256")
        source = initramfs.get("ostree_source")
        if source:
            path = self.root / source
            if not path.is_file():
                self.error(where, f"initramfs.ostree_source {source!r} does not exist")
            else:
                pins = json.loads(path.read_text())
                package = f"ostree-{pins.get('version')}-{pins.get('release')}"
                if not initramfs.get("ostree_package", "").startswith(package + "."):
                    self.error(where, f"initramfs.ostree_package does not match {source} ({package})")

    def check_boot(self, device_dir: Path, boot: dict, soc: dict | None, tier: str) -> None:
        path = device_dir / "boot.toml"
        cmdline = boot.get("cmdline", {})
        args = cmdline.get("args", [])
        for forbidden in cmdline.get("forbidden", []):
            if any(arg == forbidden or (forbidden.endswith("=") and arg.startswith(forbidden)) for arg in args):
                self.error(path, f"cmdline.args contains forbidden {forbidden!r}")
        keys = [arg.split("=", 1)[0] for arg in args]
        for generated in cmdline.get("generated", []):
            if generated in keys:
                self.error(path, f"{generated!r} is generated per image; do not fix it in args")
        if tier != "experimental" and REQUIRED_ENFORCING not in args:
            self.error(path, f"cmdline.args must contain {REQUIRED_ENFORCING!r} (SELinux enforcing)")
        if boot.get("format") == "uefi":
            device = self.load_toml(device_dir / "device.toml") or {}
            if boot.get("uefi", {}).get("dtb") != device.get("kernel", {}).get("dtb"):
                self.error(path, "UEFI device tree must match the kernel device tree")
            if tier != "experimental" and boot.get("uefi", {}).get("secure_boot") != "signed":
                self.error(path, "non-experimental UEFI profiles require signed boot artifacts")
        soc_boot = (soc or {}).get("boot", {})
        if "format" not in boot and "format" not in soc_boot:
            self.error(path, "boot format is set neither here nor in the SoC")
        if boot.get("format", soc_boot.get("format", "")).startswith("android-boot"):
            if "page_size" not in boot and "page_size" not in soc_boot:
                self.error(path, "page_size is set neither here nor in the SoC")

    def check_install_guide(self, device_dir: Path, install: dict) -> None:
        path = device_dir / "INSTALL.md"
        text = path.read_text(encoding="utf-8")
        for partition in install.get("preserve", []):
            pattern = re.compile(rf"fastboot\s+(flash|erase|format)(:\S+)?\s+{re.escape(partition)}\b")
            if pattern.search(text):
                self.error(path, f"writes or erases preserved partition {partition!r}")

    def check_kit(self, device_dir: Path, device: dict) -> None:
        """A device kit never writes a preserved partition and flashes every file it has."""
        kit = device.get("kit")
        where = device_dir / "device.toml"
        if kit is None:
            if device.get("device_repo") and device.get("form_factor") == "phone":
                self.error(where, "a phone with a [device_repo] needs a [kit] to deliver it")
            return
        preserve = set(device.get("install", {}).get("preserve", []))
        steps = kit.get("flash", [])
        if "reboot" in steps and (steps.count("reboot") != 1 or steps[-1] != "reboot"):
            self.error(where, "[kit] flash reboot must be the single final step")
        for earlier, later in (("{userdata}", "{kit}"),
                               ("{userdata}", "{boot}"),
                               ("{kit}", "{boot}")):
            first = [index for index, step in enumerate(steps) if earlier in step]
            second = [index for index, step in enumerate(steps) if later in step]
            if first and second and max(first) > min(second):
                self.error(where, f"[kit] flash must write {earlier} before {later}")
        for step in steps:
            flash = re.match(r"^(?:-S 8M )?flash ([a-z0-9_]+) ", step)
            if flash and flash.group(1) in preserve:
                self.error(where, f"[kit] flash writes preserved partition {flash.group(1)!r}")
        joined = " ".join(steps)
        for placeholder in ("{userdata}", "{boot}"):
            if placeholder not in joined:
                self.error(where, f"[kit] flash never uses {placeholder}")
        if device.get("device_repo") and "{kit}" not in joined:
            self.error(where, "[kit] flash never writes {kit}, the device repository")
        if "{kit}" in joined and not device.get("device_repo"):
            self.error(where, "[kit] flash writes {kit} but the device has no [device_repo]")

    def check_boot_update(self, device_dir: Path, device: dict, boot: dict) -> None:
        """Boot image updates write only both slots of the device's own boot partitions."""
        update = device.get("boot_update")
        if update is None:
            return
        where = device_dir / "device.toml"
        partitions = update.get("partitions", [])
        preserve = set(device.get("install", {}).get("preserve", []))
        for name in partitions:
            if name in preserve:
                self.error(where, f"[boot_update] writes preserved partition {name!r}")
            twin = name[:-1] + ("b" if name.endswith("a") else "a")
            if twin not in partitions:
                self.error(where, f"[boot_update] lists {name} without {twin}")
        if boot.get("partition") and f"{boot['partition']}_a" not in partitions:
            self.error(where, f"[boot_update] does not write the boot partition {boot['partition']!r}")
        if update.get("package") not in device.get("device_repo", {}).get("install", []):
            self.error(where, "[boot_update] package must be one of [device_repo] install")
        if "partition_size" not in boot:
            self.error(device_dir / "boot.toml", "[boot_update] needs the boot partition_size")

    def check_tests(self, device_dir: Path, vendor: str, codename: str) -> list[Path]:
        tests = device_dir / "tests"
        found = sorted(tests.glob("test_*.py")) if tests.is_dir() else []
        if not found:
            self.error(device_dir, "tests/ must hold at least one test_*.py")
        prefix = f"test_{vendor}_{codename}"
        for test in found:
            if not test.stem.startswith(prefix):
                self.error(test, f"device test files must be named {prefix}*.py so names stay unique")
        extra = {p.name for p in tests.iterdir()} - {p.name for p in found} - {"__pycache__"} if tests.is_dir() else set()
        if extra:
            self.error(tests, f"unexpected entries {sorted(extra)}")
        return found

    def check_devices(self, socs: dict[str, dict]) -> tuple[list[Path], list[tuple[Path, list[str]]]]:
        base = self.root / "devices"
        test_files: list[Path] = []
        owned: list[tuple[Path, list[str]]] = []
        codenames: dict[str, Path] = {}
        for stray in sorted(p for p in base.iterdir() if p.is_file() and p.name not in SCHEMA_FILES | {"README.md"}):
            self.error(stray, "unexpected file in devices/")
        for vendor in sorted(p for p in base.iterdir() if p.is_dir()):
            for device_dir in sorted(p for p in vendor.iterdir() if p.is_dir()):
                if device_dir.name == "__pycache__":
                    continue
                entries = {p.name for p in device_dir.iterdir()} - DEVICE_OPTIONAL
                if entries != DEVICE_FILES:
                    missing, extra = DEVICE_FILES - entries, entries - DEVICE_FILES
                    self.error(device_dir, f"must hold exactly {sorted(DEVICE_FILES)}"
                               + (f"; missing {sorted(missing)}" if missing else "")
                               + (f"; unexpected {sorted(extra)}" if extra else ""))
                    if not {"device.toml", "boot.toml"} <= entries:
                        continue
                device = self.load_toml(device_dir / "device.toml")
                boot = self.load_toml(device_dir / "boot.toml")
                if device is None or boot is None:
                    continue
                self.validate(device, base / "device.schema.json", device_dir / "device.toml")
                self.validate(boot, base / "boot.schema.json", device_dir / "boot.toml")
                if (device.get("vendor"), device.get("codename")) != (vendor.name, device_dir.name):
                    self.error(device_dir / "device.toml", "vendor/codename must match the directory path")
                codename = device.get("codename", device_dir.name)
                if codename in codenames:
                    self.error(device_dir, f"codename also used by {codenames[codename].relative_to(self.root)}")
                codenames[codename] = device_dir
                soc = socs.get(device.get("soc", ""))
                if soc is None:
                    self.error(device_dir / "device.toml", f"soc {device.get('soc')!r} has no socs/ directory")
                self.check_kernel_policy(device_dir, f"{vendor.name}/{device_dir.name}", device, soc)
                tag = device.get("kernel", {}).get("tag", "")
                release = device.get("kernel", {}).get("release", "")
                if tag and release and not tag.endswith("-" + release):
                    self.error(device_dir / "device.toml", "kernel.tag must end with the kernel release")
                self.check_kernel_source(device_dir, device.get("kernel", {}))
                self.check_kernel_fragments(device_dir, device.get("kernel", {}))
                self.check_kernel_patches(device_dir, device.get("kernel", {}))
                self.check_distribution_kernel(device_dir, device.get("kernel", {}), soc)
                self.check_initramfs(device_dir, device.get("initramfs"))
                if (device_dir / "firmware.manifest").is_file():
                    self.check_firmware_manifest(device_dir, device.get("firmware", {}))
                self.check_boot(device_dir, boot, soc, device.get("tier", ""))
                if (device_dir / "INSTALL.md").is_file():
                    self.check_install_guide(device_dir, device.get("install", {}))
                self.check_kit(device_dir, device)
                self.check_boot_update(device_dir, device, boot)
                test_files += self.check_tests(device_dir, vendor.name, device_dir.name)
                owned.append((device_dir, device.get("maintainers", [])))
        return test_files, owned

    def run(self) -> list[Path]:
        for base in ("devices", "socs"):
            if not (self.root / base).is_dir():
                self.error(base, "missing directory")
                return []
            self.check_public_tree(self.root / base)
        self.check_source_trees()
        self.check_kernel_patch_dirs()
        socs = self.check_socs()
        test_files, owned = self.check_devices(socs)
        soc_dirs = [(self.root / "socs" / key, []) for key in socs]
        self.check_codeowners(owned + soc_dirs)
        return test_files


def run_device_tests(test_files: list[Path]) -> bool:
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    for test in test_files:
        suite.addTests(loader.discover(str(test.parent), pattern=test.name, top_level_dir=str(test.parent)))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return result.wasSuccessful()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--no-tests", action="store_true", help="skip each device's own tests")
    args = parser.parse_args(argv)
    if jsonschema is None:
        print("check-devices: the jsonschema module is required (pip install jsonschema)", file=sys.stderr)
        return 2
    checker = Checker(args.root.resolve())
    test_files = checker.run()
    for message in checker.errors:
        print(f"error: {message}")
    if checker.errors:
        print(f"{len(checker.errors)} problem(s) found")
        return 1
    print(f"devices: {len({p.parent.parent for p in test_files})} valid")
    if not args.no_tests and not run_device_tests(test_files):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
