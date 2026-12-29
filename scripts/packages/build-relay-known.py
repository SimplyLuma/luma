#!/usr/bin/env python3
"""Make known.db for Luma Relay from winget-pkgs (MIT), streamed, nothing unpacked.

    build-relay-known.py OUTPUT [ARCHIVE_URL_OR_FILE] [--verdicts lab.json]

Only facts are taken: fingerprints, names, installer kinds and switches. The
verdicts of our own tests are added on top. The same input gives the same file.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import tarfile
import time
import urllib.request
from pathlib import Path
from typing import IO, Any, Iterator

SOURCE = "https://codeload.github.com/microsoft/winget-pkgs/tar.gz/refs/heads/master"
KINDS = {"nullsoft": "nsis", "inno": "inno", "burn": "burn", "wix": "msi", "msi": "msi", "msix": "msix",
         "appx": "msix", "exe": "other"}
#: Parts from elsewhere that we know how to provide.
PARTS = (
    (re.compile(r"Microsoft\.VCRedist\.2015\+\.(x86|x64|arm64)$"), "vc14-{0}"),
    (re.compile(r"Microsoft\.DotNet\.(?:Desktop)?Runtime\.(\d+)$"), "dotnet-{0}"),
    (re.compile(r"Microsoft\.EdgeWebView2Runtime$"), "webview2"),
    (re.compile(r"Microsoft\.WindowsAppRuntime\.([\d.]+)$"), "windowsapp-{0}"),
)
STANDARD = {"nsis": "/S", "burn": "/quiet /norestart", "msi": "/qn /norestart"}


def _value(name: str, *texts: str) -> str:
    for text in texts:
        found = re.search(rf"^[ \t]*(?:- )?{name}:[ \t]*(.+?)[ \t]*$", text, re.MULTILINE)
        if found:
            value = found[1]
            if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1].replace("''", "'") if value[0] == "'" else value[1:-1].replace('\\"', '"')
            return value
    return ""


def installers(text: str) -> Iterator[dict[str, Any]]:
    """The installers of one manifest. Reads the regular layout winget-pkgs enforces, no YAML library."""
    head, _, rest = text.partition("\nInstallers:")
    parts: list[str] = []
    # Only the package's own dependencies, never the "PackageIdentifier" of the file itself.
    dependencies = re.findall(r"^\s+- PackageIdentifier:\s*(\S+)", text, re.MULTILINE)
    for name in dependencies:
        for pattern, label in PARTS:
            match = pattern.match(name)
            if match:
                parts.append(label.format(*match.groups()))
    for block in re.split(r"\n[ \t]*- (?=(?:Architecture|InstallerLocale|InstallerType|Platform|Scope|MinimumOSVersion|InstallerUrl|NestedInstallerType)\b)", rest):
        digest = _value("InstallerSha256", block).lower()
        kind = _value("InstallerType", block, head)
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or kind not in KINDS:
            continue
        yield {
            "digest": digest, "kind": KINDS[kind], "parts": " ".join(sorted(set(parts))),
            "quiet": _value("Silent", block) or _value("Silent", head),
        }


def manifests(stream: IO[bytes]) -> Iterator[tuple[str, str, str]]:
    """(kind of file, package folder, text) for the manifests that matter."""
    with tarfile.open(fileobj=stream, mode="r|gz", bufsize=1 << 20) as archive:
        for member in archive:
            # tarfile remembers every entry; there are more than a million.
            archive.members.clear()  # type: ignore[attr-defined]
            if member.name.endswith((".installer.yaml", ".locale.en-US.yaml")) and member.size < 1 << 20:
                source = archive.extractfile(member)
                if source is not None:
                    yield member.name.rsplit(".", 2 if "installer" in member.name else 3)[1], os.path.dirname(member.name), source.read().decode("utf-8", "replace").replace("\r\n", "\n")


def build(stream: IO[bytes], output: Path, verdicts: dict[str, str], made: int) -> dict[str, int]:
    partial = output.with_name(f".{output.name}.partial")
    partial.unlink(missing_ok=True)
    database = sqlite3.connect(partial)
    database.executescript(
        "PRAGMA page_size=4096; PRAGMA journal_mode=OFF;"
        "CREATE TABLE about (name TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;"
        "CREATE TABLE packages (number INTEGER PRIMARY KEY, package TEXT, name TEXT, publisher TEXT, kind TEXT,"
        " quiet TEXT, parts TEXT, obstacle TEXT);"
        "CREATE TABLE files (mark BLOB PRIMARY KEY, number INTEGER) WITHOUT ROWID;")
    names: dict[str, tuple[str, str]] = {}
    found: dict[bytes, tuple[str, str, str, str]] = {}
    clash: set[bytes] = set()
    for sort, _folder, text in manifests(stream):
        package = _value("PackageIdentifier", text)
        if sort != "installer":
            names[package] = (_value("PackageName", text), _value("Publisher", text))
            continue
        for item in installers(text):
            quiet = "" if item["quiet"] == STANDARD.get(item["kind"]) else item["quiet"]
            row = (package, item["kind"], quiet, item["parts"])
            mark = bytes.fromhex(item["digest"])[:8]
            # One file under two package names is nobody's: its headers decide.
            if found.setdefault(mark, row)[0] != package:
                clash.add(mark)
    numbers: dict[tuple[str, str, str, str], int] = {}
    for mark, row in sorted(found.items()):
        if mark in clash:
            continue
        if row not in numbers:
            numbers[row] = len(numbers) + 1
            package, kind, quiet, parts = row
            name, publisher = names.get(package, ("", ""))
            database.execute("INSERT INTO packages VALUES (?,?,?,?,?,?,?,?)", (
                numbers[row], package, name or package.split(".", 1)[-1], publisher or package.split(".", 1)[0],
                kind, quiet, parts, verdicts.get(package, "")))
        database.execute("INSERT INTO files VALUES (?,?)", (mark, numbers[row]))
    count = {"files": len(found) - len(clash), "rows": len(numbers), "packages": len({row[0] for row in numbers}), "clashes": len(clash)}
    database.executemany("INSERT INTO about VALUES (?,?)", [
        ("schema", "1"), ("made", str(made)), ("source", "microsoft/winget-pkgs, MIT License, Copyright (c) Microsoft Corporation")])
    database.commit()
    database.execute("VACUUM")
    database.close()
    partial.chmod(0o644)
    os.replace(partial, output)
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path)
    parser.add_argument("archive", nargs="?", default=SOURCE)
    parser.add_argument("--verdicts", type=Path)
    arguments = parser.parse_args()
    verdicts = json.loads(arguments.verdicts.read_text()) if arguments.verdicts else {}
    made = int(os.environ.get("SOURCE_DATE_EPOCH") or time.time())
    if arguments.archive.startswith("https://"):
        request = urllib.request.Request(arguments.archive, headers={"User-Agent": "luma-relay-known"})
        with urllib.request.urlopen(request, timeout=300) as stream:
            count = build(stream, arguments.output, verdicts, made)
    else:
        with open(arguments.archive, "rb") as stream:
            count = build(stream, arguments.output, verdicts, made)
    print(json.dumps({**count, "bytes": arguments.output.stat().st_size}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
