#!/usr/bin/env python3
"""Luma Relay's list of known installers, from winget-pkgs (MIT).

    build-relay-known.py list  src/luma-relay/known/installers.tsv.xz [ARCHIVE_URL_OR_FILE] [--verdicts lab.json]
    build-relay-known.py database INSTALLERS.tsv.xz known.db

``list`` streams the whole archive, nothing is unpacked, and keeps the newest
version of each program: names, where its terms are, kinds, switches and
fingerprints. That list is in the repository; the package makes the database
from it. Only facts are taken. The same input gives the same files.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import lzma
import os
import re
import sqlite3
import sys
import tarfile
import time
import urllib.request
from pathlib import Path
from typing import IO, Any, Iterator

# The one rule for comparing names is Relay's own; the package build has it beside this file.
for _place in (Path(__file__).resolve().parents[2] / "src/luma-relay", Path.cwd()):
    if (_place / "luma_relay/known.py").is_file():
        sys.path.insert(0, str(_place))
        break
from luma_relay.known import called  # noqa: E402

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
    """(kind of file, folder of the version, text) for the manifests that matter."""
    with tarfile.open(fileobj=stream, mode="r|gz", bufsize=1 << 20) as archive:
        for member in archive:
            # tarfile remembers every entry; there are more than a million.
            archive.members.clear()  # type: ignore[attr-defined]
            name = member.name
            if member.size < 1 << 20 and (name.endswith(".installer.yaml") or ".locale." in name):
                source = archive.extractfile(member)
                if source is not None:
                    yield ("installer" if name.endswith(".installer.yaml") else "words", os.path.dirname(name),
                           source.read().decode("utf-8", "replace").replace("\r\n", "\n"))


def newer(version: str) -> tuple[tuple[int, int, str], ...]:
    """1.10 comes after 1.9, and a release after its previews."""
    return (*((0, int(part), "") if part.isdigit() else (-1, 0, part)
              for part in re.findall(r"\d+|[^\d.\-+_]+", version)), (0, -1, ""))


def web(address: str) -> str:
    return address if re.fullmatch(r"https?://[^\s\"'<>]{4,300}", address) else ""


FIELDS = ("package", "name", "publisher", "terms", "kind", "quiet", "parts", "obstacle", "marks")


def gather(stream: IO[bytes], verdicts: dict[str, str]) -> list[dict[str, str]]:
    latest: dict[str, tuple[Any, dict[str, Any]]] = {}
    for sort, folder, text in manifests(stream):
        package, version = _value("PackageIdentifier", text), _value("PackageVersion", text)
        if not package or not version:
            continue
        order = newer(version)
        if package not in latest or order > latest[package][0]:
            latest[package] = (order, {"rows": {}})
        if order != latest[package][0]:
            continue
        kept = latest[package][1]
        if sort == "words":
            if _value("ManifestType", text) == "defaultLocale" or ".locale" not in kept:
                kept[".locale"] = (_value("PackageName", text), _value("Publisher", text),
                                   web(_value("LicenseUrl", text)))
            continue
        for item in installers(text):
            quiet = "" if item["quiet"] == STANDARD.get(item["kind"]) else item["quiet"]
            kept["rows"].setdefault((item["kind"], quiet, item["parts"]), set()).add(item["digest"][:16])
    # One file under two package names is nobody's: its headers decide.
    owners: dict[str, set[str]] = {}
    for package, (_order, kept) in latest.items():
        for marks in kept["rows"].values():
            for mark in marks:
                owners.setdefault(mark, set()).add(package)
    result = []
    for package, (_order, kept) in sorted(latest.items()):
        name, publisher, terms = kept.get(".locale", ("", "", ""))
        for (kind, quiet, parts), marks in sorted(kept["rows"].items()):
            result.append({
                "package": package, "name": name or package.split(".", 1)[-1],
                "publisher": publisher or package.split(".", 1)[0], "terms": terms, "kind": kind, "quiet": quiet,
                "parts": parts, "obstacle": verdicts.get(package, ""),
                "marks": " ".join(sorted(mark for mark in marks if len(owners[mark]) == 1))})
    return result


def write_list(rows: list[dict[str, str]], output: Path, made: int) -> None:
    text = io.StringIO()
    text.write(f"# {made} microsoft/winget-pkgs, MIT License, Copyright (c) Microsoft Corporation\n")
    writer = csv.DictWriter(text, FIELDS, delimiter="\t", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    output.write_bytes(lzma.compress(text.getvalue().encode("utf-8"), preset=9 | lzma.PRESET_EXTREME))


def make_database(source: Path, output: Path) -> dict[str, int]:
    head, _, body = lzma.decompress(source.read_bytes()).decode("utf-8").partition("\n")
    rows = list(csv.DictReader(io.StringIO(body), delimiter="\t"))
    partial = output.with_name(f".{output.name}.partial")
    partial.unlink(missing_ok=True)
    database = sqlite3.connect(partial)
    database.executescript(
        "PRAGMA page_size=4096; PRAGMA journal_mode=OFF;"
        "CREATE TABLE about (name TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;"
        "CREATE TABLE packages (number INTEGER PRIMARY KEY, package TEXT, name TEXT, publisher TEXT, terms TEXT,"
        " kind TEXT, quiet TEXT, parts TEXT, obstacle TEXT, called TEXT);"
        "CREATE TABLE files (mark BLOB PRIMARY KEY, number INTEGER) WITHOUT ROWID;")
    for number, row in enumerate(rows, 1):
        database.execute("INSERT INTO packages VALUES (?,?,?,?,?,?,?,?,?,?)", (
            number, *(row[field] for field in FIELDS[:-1]), called(row["name"], row["publisher"])))
        # The same file for one person or for everybody: the plain way, which comes first.
        database.executemany("INSERT OR IGNORE INTO files VALUES (?,?)", (
            (bytes.fromhex(mark), number) for mark in row["marks"].split()))
    database.execute("CREATE INDEX by_name ON packages (called)")
    database.executemany("INSERT INTO about VALUES (?,?)", [
        ("schema", "2"), ("made", head.split()[1]), ("source", head.split(" ", 2)[2])])
    database.commit()
    database.execute("VACUUM")
    count = {"rows": len(rows), "files": database.execute("SELECT count(*) FROM files").fetchone()[0]}
    database.close()
    partial.chmod(0o644)
    os.replace(partial, output)
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("list", "database"))
    parser.add_argument("first", type=Path)
    parser.add_argument("second", nargs="?", default=SOURCE)
    parser.add_argument("--verdicts", type=Path)
    arguments = parser.parse_args()
    if arguments.what == "database":
        print(json.dumps(make_database(arguments.first, Path(arguments.second))))
        return 0
    verdicts = json.loads(arguments.verdicts.read_text()) if arguments.verdicts else {}
    made = int(os.environ.get("SOURCE_DATE_EPOCH") or time.time())
    if arguments.second.startswith("https://"):
        request = urllib.request.Request(arguments.second, headers={"User-Agent": "luma-relay-known"})
        with urllib.request.urlopen(request, timeout=300) as stream:
            rows = gather(stream, verdicts)
    else:
        with open(arguments.second, "rb") as stream:
            rows = gather(stream, verdicts)
    write_list(rows, arguments.first, made)
    print(json.dumps({"rows": len(rows), "with terms": sum(bool(row["terms"]) for row in rows),
                      "bytes": arguments.first.stat().st_size}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
