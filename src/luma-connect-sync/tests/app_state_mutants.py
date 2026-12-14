# SPDX-License-Identifier: Apache-2.0
"""Whether the judge sees what it is there for: each row breaks one rule in a copy of the code, and its kind of fault has to come.

    PYTHONPATH=.:tests python tests/app_state_mutants.py [NAME ...] [most=SEEDS]

A row: what is broken, the part that has to see it, the kinds of fault that count, and the file, the text there and
what it becomes, once or several times."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent
MUTANTS = {
    # names
    "bytes that are no text": ("names", "", "appdata_records.py", "        name = escaped(rel)\n", "        name = shown(rel)\n"),
    "one form of accents": ("names", "", "appdata_records.py", "        name = escaped(rel)\n",
                            "        import unicodedata\n        name = escaped(unicodedata.normalize('NFC', rel))\n"),
    "a percent sign is one of ours": ("names", "", "appdata_records.py", "            rel = unescaped(rel) if rel[:2] == RAW else rel\n        if rel in out:",
                                      "            rel = unescaped(rel) if rel[:2] == RAW else rel\n        from urllib.parse import unquote\n        rel = rel if _is_raw(rel) else unquote(rel, 'latin-1')\n        other = True\n        if rel in out:"),
    "a line's end ends a name": ("names", "", "appdata_records.py", "        name = escaped(rel)\n", "        name = escaped(rel.split('\\n')[0])\n"),
    # apart
    "any path": ("apart manifest", "bad-record", "appdata_records.py", "    parts = data.split(b\"/\")\n    return len(parts) <= MAX_LEVELS and not any(", "    parts = data.split(b\"/\")\n    return True or not any(",
                 "appdata.py", "                if path.parent.resolve() != staging.resolve() / Path(rel).parent:", "                if False:",
                 "appdata.py", "            if (staging / rel).parent.resolve() != base / Path(rel).parent:", "            if False:"),
    "a bad list of files ends the pass": ("apart manifest", "one-stops-all", "appdata.py", "    except records.BadRecord as error:\n        raise SnapshotAborted(str(error)) from None\n\n\n# -", "    except ZeroDivisionError as error:\n        raise SnapshotAborted(str(error)) from None\n\n\n# -",
                                          "sync.py", "            except Exception as error:      # one app's fault", "            except ZeroDivisionError as error:      # one app's fault"),
    "unreadable says synced": ("apart unreadable", "false-synced", "appdata.py", "                return self._hold(target, \"unreadable\", path=records.shown(error.filename or \".\"))\n",
                               "                return \"synced\"\n", "appversions.py", "        if info.get(\"unreadable\"):\n", "        if False:\n"),
    "unreadable for ever": ("apart unreadable", "stuck", "digests.py", "                if row is None or row[:4] != (info.st_size, info.st_mtime_ns, info.st_ctime_ns, beside):",
                            "                if row is None or row[:2] != (info.st_size, info.st_mtime_ns) or kind != \"closed\" and row[2] != info.st_ctime_ns or row[3] != beside:"),
    "an unreadable file forgets the others": ("apart unreadable", "read-again", "digests.py", "        if began is not None and abs(began - info.st_ctime_ns) < resolution(info):\n", "        if True:\n"),
    "nothing is remembered": ("apart unchanged", "read-again", "digests.py", "        if began is not None and abs(began - info.st_ctime_ns) < resolution(info):\n", "        if True:\n"),
    # the app merges
    "merged is told before it is sent": ("offers", "merged-early", "appversions.py", "        self.local.put(f\"merged:{target.app}\", [*done, state][-200:])\n",
                                         "        self.local.put(f\"merged:{target.app}\", [*done, state][-200:])\n        if row := self._versions(target).get(state):\n"
                                         "            self.engine.save(target.zone, f\"version:{state}\", {**row, \"picked\": True})\n"),
    "turned down is offered": ("offers", "turned-down", "appversions.py", " and not rows[row[\"id\"]].get(\"picked\")", ""),
    "large files go with the folder": ("offers", "only-copy large-gone", "appjournal.py", "if path.name in kept & was - named - others:", "if path.name in kept:"),
    # what a chosen version decides about
    "settings alone empty the folder": ("settings", "pick mix lost", "appfiles.py", "    if not names_files(version):\n        out.update(", "    if False:\n        out.update("),
    "a large file it lacks stays": ("parts", "pick mix", "appfiles.py", "    files = out[\"files\"]\n",
                                    "    files = out[\"files\"]\n    files.update({rel: entry for rel, entry in here[\"files\"].items() if entry.get(\"large\") and rel not in files})\n"),
    "an only copy goes by its age": ("offers", "only-copy large-gone", "appversions.py", "        if not row.get(\"large\"):\n            return 0\n", "        return 0\n"),
}


def broken(name: str, most: int) -> str:
    part, kinds, *rows = MUTANTS[name]
    with tempfile.TemporaryDirectory(prefix="mutant-") as root:
        tree = Path(root) / "tree"
        shutil.copytree(TREE, tree, ignore=shutil.ignore_patterns("__pycache__", "*.orig"))
        for file, old, new in zip(*[iter(rows)] * 3):
            path = tree / "luma_connect_sync" / file
            text = path.read_text()
            if text.count(old) != 1:
                return f"its text is {text.count(old)} times in {file}"
            path.write_text(text.replace(old, new))
        env = {**os.environ, "PYTHONPATH": ".:tests", "PYTHONDONTWRITEBYTECODE": "1"}
        for seed in range(most):
            if part.startswith("apart "):
                call = ["tests/app_state_apart.py", str(seed), str(seed + 1), f"kind={part[6:]}"]
            else:
                call = ["tests/app_state_histories.py", "new", str(seed), str(seed + 1), f"profile={part}", "keep"]
            out = subprocess.run([sys.executable, "-W", "ignore", *call], cwd=tree, env=env, capture_output=True, text=True).stdout
            found = [line for line in out.splitlines() if "=> " in line]
            if found and (not kinds or any(f"=> {kind}:" in found[0] for kind in kinds.split())):
                return f"seen, seed {seed}: {found[0].split('=> ', 1)[1][:150]}"
            if found:
                print(f"   {name}, seed {seed}, another kind: {found[0].split('=> ', 1)[1][:150]}", flush=True)
    return f"NOT seen in {most}"


def main() -> int:
    most = next((int(a[5:]) for a in sys.argv[1:] if a.startswith("most=")), 40)
    names, bad = [a for a in sys.argv[1:] if not a.startswith("most=")] or list(MUTANTS), 0
    for name in names:
        said = broken(name, most)
        bad += not said.startswith("seen")
        print(f"{name} ({MUTANTS[name][0]}): {said}", flush=True)
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
