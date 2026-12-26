# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Build offline lists from wordfreq 3.1.1. Keep license information with the data."""

from importlib.metadata import metadata, version
from pathlib import Path
from string import ascii_lowercase

from wordfreq import iter_wordlist, zipf_frequency

if version("wordfreq") != "3.1.1":
    raise SystemExit("Install wordfreq==3.1.1 in the build environment")

for lang in ("en", "tr"):
    allowed = set(ascii_lowercase + ("çğıöşüâîû" if lang == "tr" else "'"))
    entries = {}
    for word in iter_wordlist(lang):
        if (
            2 <= len(word) <= 22
            and not set(word) - allowed
            and not word.startswith("'")
            and not word.endswith("'")
        ):
            entries[word] = round(zipf_frequency(word, lang) * 100)
        if len(entries) == 48000:
            break
    Path(f"{lang}.tsv").write_text("".join(f"{n}\t{w}\n" for w, n in entries.items()))
    print(lang, len(entries), min(entries.values()))
text = metadata("wordfreq").get_payload()
Path("WORDLISTS.md").write_text(
    """# Word lists
The files en.tsv and tr.tsv are adaptations of wordfreq 3.1.1 (Robyn Speer and contributors, https://github.com/rspeer/wordfreq). Distributed under CC BY-SA 4.0, https://creativecommons.org/licenses/by-sa/4.0/. Filtered by alphabet, length and rank. Frequencies scaled to integer hundredths of a Zipf unit. No code or raw corpora are included. Upstream credits follow.

"""
    + text[text.index("## License\n") :]
)
