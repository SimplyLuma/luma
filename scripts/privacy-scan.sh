#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Redacting privacy-identifier scanner for text source files.
# Usage: scripts/privacy-scan.sh [file-or-directory ...]
#        scripts/privacy-scan.sh --reatoll
# Exit: 0 = clean, 1 = findings, 2 = scope/read error.
# Binary files and Git history are outside this scanner's scope.

exec python3 - "$@" <<'PY'
from collections import Counter
from pathlib import Path
import re
import sys

HEX2 = r"[0-9A-Fa-f]{2}"
HEX_BYTE = rf"0x{HEX2}"
DEC_BYTE = r"(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
DOTALL = re.DOTALL | re.IGNORECASE
PATTERNS = [
    ("MAC address (colon)", re.compile(rf"(?<![0-9A-Fa-f])(?:{HEX2}:){{5}}{HEX2}(?![0-9A-Fa-f])", re.IGNORECASE)),
    ("MAC address (hyphen)", re.compile(rf"(?<![0-9A-Fa-f])(?:{HEX2}-){{5}}{HEX2}(?![0-9A-Fa-f])", re.IGNORECASE)),
    ("Python hex byte-array MAC candidate", re.compile(rf"bytes\s*\(\s*\[\s*{HEX_BYTE}(?:\s*,\s*{HEX_BYTE}){{5}}\s*\]\s*\)", DOTALL)),
    ("C hex byte-array MAC candidate", re.compile(rf"\{{\s*{HEX_BYTE}(?:\s*,\s*{HEX_BYTE}){{5}}\s*\}}", DOTALL)),
    ("Python decimal byte-array MAC candidate", re.compile(rf"bytes\s*\(\s*\[\s*{DEC_BYTE}(?:\s*,\s*{DEC_BYTE}){{5}}\s*\]\s*\)", DOTALL)),
    ("Escaped-byte MAC candidate", re.compile(r"(?:\\{1,2}x[0-9A-Fa-f]{2}){6}", re.IGNORECASE)),
    ("Hex-string MAC candidate", re.compile(r"bytes\s*\.\s*fromhex\s*\(\s*['\"](?:[0-9A-Fa-f]{2}\s*){6}['\"]\s*\)", re.IGNORECASE)),
    ("Labeled unseparated MAC candidate", re.compile(r"\b(?:bd_?addr|bdaddr|mac(?:_address)?)\b\s*[:=]\s*['\"]?[0-9a-f]{12}(?![0-9a-f])", re.IGNORECASE)),
    ("IMEI/ICCID/15-20 digit candidate", re.compile(r"(?<![0-9A-Za-z.])[0-9]{15,20}(?![0-9A-Za-z.])")),
    ("Labeled device-identifier digits", re.compile(r"\b(?:imei|iccid|imsi|serial(?:\s+number)?)\b\s*[:=#-]?\s*[0-9]{15,20}\b", re.IGNORECASE)),
    ("RFC1918 IP address", re.compile(r"\b(?:192\.168\.[0-9]+\.[0-9]+|10\.[0-9]+\.[0-9]+\.[0-9]+|172\.(?:1[6-9]|2[0-9]|3[01])\.[0-9]+\.[0-9]+)\b")),
    ("Home directory path", re.compile(r"/home/[A-Za-z_][A-Za-z0-9_.-]*/")),
    ("Internal hostname candidate", re.compile(r"\b(?:calimero|servo)\b", re.IGNORECASE)),
]


def reatoll_inputs():
    roots = [
        Path("devices/realme/reatoll"),
        Path("docs/devices/reatoll"),
        Path("patches/rmtfs"),
        Path("THIRD-PARTY-SOURCES.md"),
    ]
    if Path("pr-body-draft.md").exists():
        roots.append(Path("pr-body-draft.md"))
    for base_name in ("src", "packaging", "patches"):
        base = Path(base_name)
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if "reatoll" in path.name.lower():
                roots.append(path)
    return roots


def iter_files(inputs):
    seen = set()
    errors = []
    for raw in inputs:
        path = Path(raw)
        if not path.exists():
            errors.append(f"scope error: {path} does not exist")
            continue
        candidates = [path] if path.is_file() else sorted(path.rglob("*")) if path.is_dir() else []
        for candidate in candidates:
            if not candidate.is_file() or candidate.is_symlink():
                continue
            if candidate.name == "privacy-scan.sh" or ".git" in candidate.parts:
                continue
            key = str(candidate.absolute())
            if key not in seen:
                seen.add(key)
                yield candidate
    for error in errors:
        print(error, file=sys.stderr)
    if errors:
        raise ScopeError


class ScopeError(Exception):
    pass


def main():
    args = sys.argv[1:]
    if args == ["--reatoll"]:
        inputs = reatoll_inputs()
    elif "--reatoll" in args:
        print("scope error: --reatoll cannot be combined with other paths", file=sys.stderr)
        return 2
    else:
        inputs = [Path(arg) for arg in args] if args else [Path(name) for name in ("devices", "docs", "src", "packaging", "patches")]
    findings = set()
    file_count = 0
    try:
        for path in iter_files(inputs):
            try:
                data = path.read_bytes()
            except OSError as exc:
                print(f"read error: {path}: {exc.strerror}", file=sys.stderr)
                return 2
            if b"\0" in data:
                continue
            file_count += 1
            text = data.decode("utf-8", errors="ignore")
            for name, pattern in PATTERNS:
                for match in pattern.finditer(text):
                    line = text.count("\n", 0, match.start()) + 1
                    findings.add((str(path), line, name))
    except ScopeError:
        return 2

    for path, line, name in sorted(findings):
        print(f"{path}:{line}: {name} [match redacted]")
    if findings:
        counts = Counter(name for _, _, name in findings)
        for name, count in sorted(counts.items()):
            print(f"summary: {name}: {count}")
        print(f"privacy-scan: {len(findings)} finding(s) in {file_count} text file(s); matches redacted")
        return 1
    print(f"privacy-scan: CLEAN — {file_count} text file(s) in requested scope; binary files and Git history not scanned")
    return 0


raise SystemExit(main())
PY
