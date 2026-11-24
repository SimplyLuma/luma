#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Classify the labelled set and compare it with the hand labels (ADR-052 Amendment 1, gate 4).

    run.py corpus.json OUT_DIRECTORY

Writes OUT_DIRECTORY/results.tsv (every request: id, kind, label, flags, refusal,
first reasons) and OUT_DIRECTORY/report.txt (agreement, the hard requirement
"no application classified as a system module or system tool", every
disagreement). Exits non-zero when the gate fails: agreement under 98 % or any
application classified as a system module.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from luma_installer import classify as c  # noqa: E402

PRIVILEGED = (c.SYSTEM_MODULE, c.SYSTEM_TOOL)


def info(data: dict) -> c.PackageInfo:
    return c.PackageInfo(
        data["name"], data.get("version", ""), data.get("family", "deb"), data.get("architecture", ""),
        data.get("fields", {}), tuple(data.get("depends", ())), (), (), tuple(data.get("files", ())), (),
        tuple(c.DesktopEntry(entry["path"], entry.get("exec"), entry.get("no_display"), entry.get("terminal", False),
                             tuple(entry.get("categories") or ())) for entry in data.get("desktop", ())),
        tuple(c.Policy(policy["path"], tuple(policy["exec_paths"]) if policy.get("exec_paths") is not None else None)
              for policy in data.get("policies", ())),
        tuple(data.get("setuid", ())), tuple(data.get("capabilities", ())))


def labels() -> dict[str, tuple[str, str, str]]:
    out = {}
    for line in (HERE / "expectations.tsv").read_text().splitlines():
        if line.startswith(("#", "id\t")) or not line.strip():
            continue
        parts = line.split("\t") + ["", "", ""]
        out[parts[0]] = (parts[1], parts[2], parts[3])
    return out


def main() -> int:
    corpus, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    expected = labels()
    rows, missing, unlabelled = [], [], []
    for row in json.loads(corpus.read_text())["rows"]:
        if row.get("missing"):
            missing.append(row["id"])
            continue
        request = c.Request(info(row["package"]), tuple(info(dep) for dep in row["dependencies"]),
                            arrival=c.COMMAND, release=row["release"])
        result = c.classify(request)
        label = expected.get(row["id"])
        if label is None:
            unlabelled.append(row["id"])
        rows.append((row, result, label))

    lines = ["id\tkind\texpected\tadr\tagree\tflags\trefused\treasons"]
    for row, result, label in rows:
        kind = result.kind
        lines.append("\t".join([row["id"], kind, label[0] if label else "", label[1] if label else "",
                                "yes" if label and label[0] == kind else "no", ",".join(result.flags),
                                result.refused, " | ".join(result.reasons[:4])]))
    (out / "results.tsv").write_text("\n".join(lines) + "\n")

    judged = [(row, result, label) for row, result, label in rows if label]
    agree = [item for item in judged if item[2][0] == item[1].kind]
    wrong = [item for item in judged if item[2][0] != item[1].kind]
    app_privileged = [item for item in judged if item[2][0] == c.APPLICATION and item[1].kind in PRIVILEGED]
    adr_rows = [item for item in judged if item[2][1] not in ("", "-")]
    by_family = Counter(row["id"].split(":")[0] for row, _, _ in judged)
    agree_family = Counter(row["id"].split(":")[0] for row, _, _ in agree)
    confusion = Counter((label[0], result.kind) for _, result, label in wrong)
    rate = len(agree) / len(judged) if judged else 0.0
    # The same comparison with the ADR's literal kind where a label disputes it: how
    # faithfully the classifier implements ADR-052 as written.
    adr_agree = [item for item in judged
                 if (item[2][1] if item[2][1] not in ("", "-") else item[2][0]) == item[1].kind]
    report = [
        f"Labelled set: {len(judged)} requests ({', '.join(f'{k} {v}' for k, v in sorted(by_family.items()))}); "
        f"{len(missing)} names missing from the release; {len(unlabelled)} unlabelled.",
        f"Agreement: {len(agree)}/{len(judged)} = {rate:.2%} "
        f"({', '.join(f'{k} {agree_family[k]}/{v}' for k, v in sorted(by_family.items()))}). Gate: >= 98 %.",
        f"Applications classified as system modules or system tools: {len(app_privileged)} (gate: 0).",
        f"Agreement with ADR-052's literal rules (the ADR column where a label disputes them): "
        f"{len(adr_agree)}/{len(judged)} = {len(adr_agree) / len(judged):.2%}.",
        f"Rows where the label differs from ADR-052's literal rules: {len(adr_rows)}; "
        f"the classifier follows the label in {sum(1 for _, r, l in adr_rows if r.kind == l[0])}.",
        "", "Label distribution: " + ", ".join(f"{k} {v}" for k, v in Counter(l[0] for _, _, l in judged).most_common()),
        "Disagreements by (label -> classifier): " + ", ".join(f"{a}->{b} {n}" for (a, b), n in confusion.most_common()),
        "", "Disagreements:"]
    for row, result, label in wrong:
        note = f" [label note: {label[2]}]" if label[2] else ""
        adr = f" [ADR rules: {label[1]}]" if label[1] not in ("", "-") else ""
        report.append(f"  {row['id']}: label {label[0]}, classifier {result.kind}{adr}{note}")
        for reason in result.reasons[:3]:
            report.append(f"      - {reason}")
    if missing:
        report += ["", "Missing from the release: " + ", ".join(missing)]
    if unlabelled:
        report += ["", "Unlabelled: " + ", ".join(unlabelled)]
    (out / "report.txt").write_text("\n".join(report) + "\n")
    print("\n".join(report[:8]))
    return 0 if rate >= 0.98 and not app_privileged and not unlabelled else 1


if __name__ == "__main__":
    sys.exit(main())
