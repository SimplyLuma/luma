#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build the curated lists: data/classify/curated-<release>.json and their review queues.

    curate.py META WORK OUT_DATA_DIR QUEUE_DIR [--ubuntu N] [--fedora N] [--commit SHA]

Targets: Ubuntu 24.04's most installed packages (Debian popcon by_inst, names Ubuntu has),
and Fedora 45's packages in any comps group, then those with a launcher, a unit or a
program in /usr/bin or /usr/sbin. Every entry is pre-labelled with classify() (the rules,
not a list) on package facts: the indices for all, and the package file itself where the
index facts leave the classifier unsure (a choice, a system tool, an application) or a
launcher, a polkit policy, a unit, an autostart entry or an sbin program matters
(inspect_packages.py, checksummed, bandwidth-capped, nothing run).

The second opinion is the distributions' own metadata (metadata-map.txt): AppStream
component types, Debian debtags and Fedora comps groups. An entry is unanimous when that
metadata gives one class and it is the classifier's default; every other entry, and a
fixed-seed 5 % sample of the unanimous ones, goes to the review queue (review_queue.py).
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import lzma
import re
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE))
import build_corpus as bc  # noqa: E402
import inspect_packages as inspect  # noqa: E402
import review_queue  # noqa: E402
from luma_installer import classify as c  # noqa: E402
from run import info  # noqa: E402

RELEASES = {"deb": "ubuntu-24.04", "rpm": "fedora-45"}
LIST_FORMAT = 1


# -- targets ------------------------------------------------------------------------------

def ubuntu_targets(meta: Path, count: int) -> list[str]:
    packages = bc.load_ubuntu(meta)
    ranked: list[str] = []
    with gzip.open(meta / "popcon" / "by_inst.gz", "rt", errors="replace") as stream:
        for line in stream:
            parts = line.split()
            if line.startswith("#") or len(parts) < 3:
                continue
            if parts[1] in packages and parts[1] not in ranked:
                ranked.append(parts[1])
                if len(ranked) >= count:
                    break
    return ranked


def fedora_targets(meta: Path, count: int) -> list[str]:
    packages = bc.load_fedora(meta)
    root = ET.fromstring(bc.zstd_text(meta / "fedora" / "updates-comps-Everything.x86_64.xml.zst"))
    names: list[str] = []
    for group in root.findall("group"):
        for item in group.findall("packagelist/packagereq"):
            if item.text in packages and item.text not in names:
                names.append(item.text)
    flags: dict[str, int] = {}
    for tag in ("releases", "updates"):
        text = bc.zstd_text(meta / "fedora" / f"{tag}-filelists.xml.zst")
        for _, element in ET.iterparse(io.BytesIO(text), events=("end",)):
            if element.tag != f"{{{bc.NS['f']}}}package":
                continue
            name, rank = element.get("name"), 9
            for item in element.findall("f:file", bc.NS):
                path = item.text or ""
                if fnmatchcase(path, "/usr/share/applications/*.desktop"):
                    rank = min(rank, 0)
                elif re.match(r"^/usr/lib/systemd/(system|user)/[^/]+\.(service|socket|timer)$", path):
                    rank = min(rank, 1)
                elif path.startswith(("/usr/bin/", "/usr/sbin/")):
                    rank = min(rank, 2)
            if rank < 9 and name in packages:
                flags[name] = min(rank, flags.get(name, 9))
            element.clear()
    rest = sorted((name for name in flags if name not in names), key=lambda name: (flags[name], name))
    return (names + rest)[:count]


# -- the distributions' metadata ----------------------------------------------------------

def read_map() -> dict[str, list[tuple[str, str]]]:
    sections: dict[str, list[tuple[str, str]]] = defaultdict(list)
    section = ""
    for raw in (HERE / "metadata-map.txt").read_text().splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if line.startswith("["):
            section = line.strip("[] ")
            continue
        if section == "rpm-group":  # group names hold spaces: the class is the last word
            pattern, kind = line.rsplit(None, 1)
        else:
            pattern, kind = line.rsplit(None, 1)
        sections[section].append((pattern.strip(), kind))
    return sections


def appstream_types(meta: Path, family: str) -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    if family == "deb":
        for path in sorted((meta / "ubuntu").glob("*-Components.yml.gz")):
            for document in gzip.open(path, "rt", errors="replace").read().split("\n---\n"):
                kind = re.search(r"^Type: (\S+)$", document, re.M)
                package = re.search(r"^Package: (\S+)$", document, re.M)
                if kind and package:
                    found[package.group(1)].add(kind.group(1))
    else:
        root = ET.fromstring(gzip.open(meta / "fedora" / "appstream-45.xml.gz").read())
        for component in root.findall("component"):
            package = component.findtext("pkgname")
            if package:
                found[package].add(component.get("type") or "generic")
    return found


DEBIAN_SECTIONS: dict[str, str] = {}


def debtags(meta: Path) -> dict[str, set[str]]:
    """Debian's debtags by package name; also fills DEBIAN_SECTIONS (Debian's Section field)."""
    tags: dict[str, set[str]] = {}
    for path in sorted((meta / "debian").glob("trixie-*-Packages.xz")):
        for stanza in lzma.open(path, "rt", errors="replace").read().split("\n\n"):
            name = re.search(r"^Package: (\S+)", stanza, re.M)
            tag = re.search(r"^Tag: (.*(?:\n .*)*)", stanza, re.M)
            section = re.search(r"^Section: (\S+)", stanza, re.M)
            if name and section:
                DEBIAN_SECTIONS[name.group(1)] = section.group(1).rsplit("/", 1)[-1]
            if name and tag:
                tags[name.group(1)] = {item.strip() for item in tag.group(1).replace("\n", " ").split(",") if item.strip()}
    return tags


def comps_groups(meta: Path) -> dict[str, set[str]]:
    root = ET.fromstring(bc.zstd_text(meta / "fedora" / "updates-comps-Everything.x86_64.xml.zst"))
    groups: dict[str, set[str]] = defaultdict(set)
    for group in root.findall("group"):
        for item in group.findall("packagelist/packagereq"):
            groups[item.text].add(group.findtext("id"))
    return groups


def _debtags_class(tags: set[str], rules: list[tuple[str, str]]) -> str:
    for pattern, kind in rules:
        terms = [term.strip() for term in pattern.split("&")]
        if all(any(fnmatchcase(tag, alternative.strip()) for tag in tags for alternative in term.split("|"))
               for term in terms):
            return kind
    return ""


def metadata_opinion(name: str, family: str, appstream: dict, tags: dict, groups: dict,
                     mapping: dict, fields: dict | None = None) -> dict:
    sources: dict[str, str] = {}
    fields = fields or {}
    section = (fields.get("Section") or "").rsplit("/", 1)[-1]
    if family == "deb" and section:
        kind = next((kind for pattern, kind in mapping["section"] if fnmatchcase(section, pattern)), "")
        debian = DEBIAN_SECTIONS.get(name, "")
        if not kind and debian:  # Debian's finer section where Ubuntu's abstains (node-* in web -> javascript)
            kind = next((kind for pattern, kind in mapping["section"] if fnmatchcase(debian, pattern)), "")
        if kind:
            sources["section"] = kind
    group = fields.get("Group") or ""
    if family == "rpm" and group and group != "Unspecified":
        kind = next((kind for pattern, kind in mapping["rpm-group"] if fnmatchcase(group, pattern)), "")
        if kind:
            sources["rpm-group"] = kind
    types = appstream.get(name, set())
    order = ("desktop-application", "desktop", "console-application")
    kinds = {kind for pattern, kind in mapping["appstream"] for value in types if fnmatchcase(value, pattern)}
    preferred = next((value for value in order if value in types), "")
    if preferred:
        kinds = {kind for pattern, kind in mapping["appstream"] if fnmatchcase(preferred, pattern)}
    if len(kinds) == 1:
        sources["appstream"] = kinds.pop()
    if family == "deb" and name in tags:
        kind = _debtags_class(tags[name], mapping["debtags"])
        if kind:
            sources["debtags"] = kind
    if family == "rpm":
        kinds = {kind for group in groups.get(name, ()) for pattern, kind in mapping["comps"]
                 if fnmatchcase(group, pattern)}
        if len(kinds) == 1:
            sources["comps"] = kinds.pop()
    values = set(sources.values())
    return {"class": values.pop() if len(values) == 1 else ("conflict" if values else ""), "sources": sources}


# -- the pipeline -------------------------------------------------------------------------

def classify_rows(rows: list[dict], release: str) -> dict[str, c.Classification]:
    out = {}
    for row in rows:
        if row.get("missing"):
            continue
        request = c.Request(info(row["package"]), tuple(info(dep) for dep in row["dependencies"]),
                            release=release, dependents=tuple(info(dep) for dep in row.get("dependents", ())),
                            curated=False)
        out[row["package"]["name"]] = c.classify(request)
    return out


def needs_file(row: dict, result: c.Classification) -> bool:
    files = row["package"]["files"]
    return result.kind in (c.CHOICE, c.SYSTEM_TOOL, c.APPLICATION) or any(
        fnmatchcase(path, pattern) for path in files for pattern in (
            "/usr/share/applications/*.desktop", "/usr/share/polkit-1/actions/*", "/etc/xdg/autostart/*",
            "*/systemd/system/*.service", "*/systemd/system/*.socket", "*/systemd/user/*.service",
            "/usr/sbin/*", "/sbin/*"))


def entry(row: dict, result: c.Classification, opinion: dict) -> dict:
    agreement = ("unanimous" if opinion["class"] and opinion["class"] == result.default else
                 "disagree" if opinion["class"] and opinion["class"] != "conflict" else
                 "metadata-conflict" if opinion["class"] == "conflict" else "no-metadata")
    out = {"version": row["package"]["version"], "kind": result.kind, "default": result.default,
           "source": "classifier+metadata" if agreement == "unanimous" else "classifier",
           "agreement": agreement, "facts": "package" if row["package"].get("inspected") else "index",
           "metadata": opinion}
    for key in ("choices", "notice", "add_on", "add_on_of", "refused", "flags"):
        value = getattr(result, key)
        if value:
            out[key] = list(value) if isinstance(value, tuple) else value
    if result.ask:
        out["ask"] = True
    out["reasons"] = list(result.reasons[:3])
    return out


def curate(family: str, meta: Path, work: Path, names: list[str], commit: str) -> tuple[dict, dict]:
    release = RELEASES[family]
    facts_code = bc.code_facts(meta)
    rows = (bc.build_ubuntu if family == "deb" else bc.build_fedora)(meta, names, facts_code, True)
    rows = [row for row in rows if not row.get("missing")]
    print(f"{release}: {len(rows)} rows", flush=True)
    first = classify_rows(rows, release)
    chosen = [row for row in rows if needs_file(row, first[row["package"]["name"]])]
    selection = work / f"inspect-{release}.json"
    selection.write_text(json.dumps({"rows": chosen}))
    facts_path = work / "facts.json"
    volume = inspect.read_all(facts_path, inspect.wanted_packages([selection]))
    bc.apply_facts(rows, json.loads(facts_path.read_text()))
    results = classify_rows(rows, release)
    mapping = read_map()
    appstream = appstream_types(meta, family)
    tags = debtags(meta) if family == "deb" else {}
    groups = comps_groups(meta) if family == "rpm" else {}
    entries = {}
    for row in rows:
        name = row["package"]["name"]
        opinion = metadata_opinion(name, family, appstream, tags, groups, mapping, row["package"]["fields"])
        entries[name] = entry(row, results[name], opinion)
    counts = defaultdict(int)
    for value in entries.values():
        counts[value["agreement"]] += 1
    data = {"format": LIST_FORMAT, "distro": release.split("-")[0], "release": release, "list_version": 1,
            "classifier_version": c.CLASSIFIER_VERSION, "generator_commit": commit,
            "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "signature": "unsigned (minisign detached signature to add: curated-<release>.json.minisig)",
            "counts": dict(sorted(counts.items())), "inspected_rows": len(chosen), "entries": entries}
    stats = {"rows": len(rows), "inspected_rows": len(chosen), "download_bytes": volume, **counts}
    return data, stats


def recompute(meta: Path, curated: Path, queues: Path) -> dict:
    """Recompute the metadata opinions, agreement and queue of an existing list (no classification)."""
    data = json.loads(curated.read_text())
    release = data["release"]
    family = "deb" if release.startswith("ubuntu") else "rpm"
    packages = bc.load_ubuntu(meta) if family == "deb" else bc.load_fedora(meta)
    mapping = read_map()
    appstream = appstream_types(meta, family)
    tags = debtags(meta) if family == "deb" else {}
    groups = comps_groups(meta) if family == "rpm" else {}
    counts = defaultdict(int)
    for name, value in data["entries"].items():
        opinion = metadata_opinion(name, family, appstream, tags, groups, mapping, packages.get(name, {}))
        default = value.get("default", value["kind"])
        agreement = ("unanimous" if opinion["class"] and opinion["class"] == default else
                     "disagree" if opinion["class"] and opinion["class"] != "conflict" else
                     "metadata-conflict" if opinion["class"] == "conflict" else "no-metadata")
        if value.get("agreement") != "reviewed":
            value.update(metadata=opinion, agreement=agreement,
                         source="classifier+metadata" if agreement == "unanimous" else "classifier")
        counts[value["agreement"]] += 1
    data["counts"] = dict(sorted(counts.items()))
    curated.write_text(review_queue.canonical(data))
    rows, unanimous, audited = review_queue.queue_rows(data["entries"], release)
    review_queue.write_queue(queues / f"queue-{release}.tsv", rows)
    return {"rows": len(data["entries"]), **counts, "audited": audited, "queued": len(rows)}


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--recompute":
        meta, queues = Path(sys.argv[2]), Path(sys.argv[3])
        summary = {}
        for curated in sys.argv[4:]:
            summary[Path(curated).name] = recompute(meta, Path(curated), queues)
            print(Path(curated).name, summary[Path(curated).name], flush=True)
        return 0
    parser = argparse.ArgumentParser()
    parser.add_argument("meta", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("queues", type=Path)
    parser.add_argument("--ubuntu", type=int, default=7000)
    parser.add_argument("--fedora", type=int, default=3000)
    parser.add_argument("--commit", default="unknown")
    arguments = parser.parse_args()
    arguments.out.mkdir(parents=True, exist_ok=True)
    arguments.queues.mkdir(parents=True, exist_ok=True)
    summary = {}
    for family, names in (("deb", ubuntu_targets(arguments.meta, arguments.ubuntu)),
                          ("rpm", fedora_targets(arguments.meta, arguments.fedora))):
        data, stats = curate(family, arguments.meta, arguments.work, names, arguments.commit)
        release = data["release"]
        (arguments.out / f"curated-{release}.json").write_text(review_queue.canonical(data))
        rows, unanimous, audited = review_queue.queue_rows(data["entries"], release)
        review_queue.write_queue(arguments.queues / f"queue-{release}.tsv", rows)
        stats.update({"unanimous": unanimous, "audited": audited, "queued": len(rows)})
        summary[release] = stats
        print(release, stats, flush=True)
    (arguments.queues / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
