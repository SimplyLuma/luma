"""Who made a package: what was checked, and what the package only says.

Only the code here that checked a signature may produce ``SIGNED``; every view takes the state from
the ``Signature`` and never from a name. The name beside "Signed by" is the one on the key, from the
computer's own key store. A maintainer, vendor or packager field is the package's own claim.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unicodedata
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

#: Where Luma and Fedora install the keys this computer trusts for RPM packages.
RPM_KEYS = Path("/etc/pki/rpm-gpg")
TOOL_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
KEY_LIMIT = 1024 * 1024


class State(str, Enum):
    UNCHECKED = "unchecked"        # Valet does not check this format
    UNSIGNED = "unsigned"
    SIGNED = "signed"              # valid, by a key in the computer's key store
    UNKNOWN_KEY = "unknown-key"    # signed by a key that is not in it
    BROKEN = "broken"              # signed, and the signature or the contents do not hold
    DAMAGED = "damaged"            # not signed, and the contents do not match their checksums


@dataclass(frozen=True)
class Signature:
    state: State = State.UNCHECKED
    #: The name on the key that signed; only with SIGNED.
    signer: str = ""

    @property
    def broken(self) -> bool:
        """Never installed: neither the signature nor the contents say this is what somebody made."""
        return self.state in (State.BROKEN, State.DAMAGED)

    @property
    def advice(self) -> str:
        if self.state is State.BROKEN:
            return "This file’s signature isn’t valid. It may have been changed or damaged. Download it again."
        if self.state is State.DAMAGED:
            return "This file has been changed or damaged. Download it again."
        return ""

    @property
    def words(self) -> str:
        """The Signature line under Advanced."""
        return {State.SIGNED: f"Checked, by {safe_name(self.signer)}", State.UNSIGNED: "None",
                State.UNKNOWN_KEY: "Made with a key this computer doesn’t know", State.BROKEN: "Not valid",
                State.DAMAGED: "None. The file has been changed or damaged"}.get(self.state, "Not checked")


@dataclass(frozen=True)
class Origin:
    """One line about who made a package. ``state`` decides how it looks, never ``value``."""
    label: str
    value: str
    state: State

    @property
    def signed(self) -> bool:
        return self.state is State.SIGNED

    @property
    def broken(self) -> bool:
        return self.state in (State.BROKEN, State.DAMAGED)

    @property
    def sentence(self) -> str:
        return f"{self.label} {self.value.lower() if self.broken else self.value}"

    @property
    def text(self) -> str:
        """The sentence as one label: a right-to-left name keeps its own direction."""
        return self.sentence if self.broken else f"{self.label} \u2068{self.value}\u2069"


def origin_of(signature: Signature, claim: str = "", *, limit: int = 64) -> Origin | None:
    """What a view says about where a package comes from; None says nothing."""
    if signature.broken:
        return Origin(*(("Signature", "Not valid") if signature.state is State.BROKEN else
                        ("File", "Changed or damaged")), signature.state)
    if signature.state is State.SIGNED and (signer := safe_name(signature.signer, limit)):
        return Origin("Signed by", signer, State.SIGNED)
    name = safe_name("" if claim == "Not declared" else claim, limit)
    state = State.UNCHECKED if signature.state is State.SIGNED else signature.state
    return Origin("Says it’s from", name, state) if name else None


# -- names -------------------------------------------------------------------------------------

_KEPT_SYMBOLS = frozenset("®©™+")
_LOOKS_LIKE_A_CHECK = frozenset("√ꪜ")


def safe_text(value: object, limit: int = 20000) -> str:
    """Text from a package without characters that hide, reorder or break other text."""
    text = str(value)[:limit + 1]
    kept = "".join(c for c in text if c == "\n" or unicodedata.category(c)[0] != "C")
    return kept if len(text) <= limit else kept[:limit] + "…"


def safe_name(value: object, limit: int = 64) -> str:
    """A name on one line: no control or direction characters, no check marks, shields or emoji,
    no stacked accents, no mail address, and at most LIMIT letters."""
    text = unicodedata.normalize("NFC", str(value or "")[:4096])
    kept, marks = [], 0
    for c in text:
        kind = unicodedata.category(c)
        marks = marks + 1 if kind == "Mn" else 0 if kind != "So" else 9
        if kind[0] == "Z" or c in "\t\n\r":
            kept.append(" ")
        elif c in _KEPT_SYMBOLS or not (kind[0] == "C" or kind in ("So", "Me") or c in _LOOKS_LIKE_A_CHECK
                                        or marks > 2 or (kind in ("Sk", "Sm") and not c.isascii())):
            kept.append(c)
    name = " ".join("".join(kept).split())
    name = re.sub(r"\s*<[^<>]*@[^<>]*>?\s*$", "", name) or name.strip("<>")
    return name if len(name) <= limit else name[:limit - 1].rstrip() + "…"


# -- RPM ---------------------------------------------------------------------------------------

# "    Header OpenPGP V4 RSA/SHA256 signature, key fingerprint: 36f6…: OK" (rpm 6)
# "    Header V4 RSA/SHA256 Signature, key ID 6d9f90a6: NOKEY" (rpm 4)
_SIGNATURE = re.compile(r"\s+(?P<what>[\w /-]*?)\s*signature, key (?:fingerprint|id):? (?P<key>[0-9a-f]{8,64}): (?P<result>\w+)",
                        re.I)
_DIGEST = re.compile(r"\s+(?P<what>Header|Payload|Legacy|MD5|V\d)[\w /-]*digest: (?P<result>\w+)", re.I)


def _tool(arguments: list[str], *, stdin=None) -> str:
    try:
        result = subprocess.run(arguments, check=False, capture_output=True, text=True, errors="replace", timeout=60,
                                stdin=stdin if stdin is not None else subprocess.DEVNULL,
                                env={"PATH": TOOL_PATH, "LANG": "C.UTF-8", "HOME": "/nonexistent"})
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout


def _rpm_check(database: Path, package: Path) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
    """(signatures, digests) of PACKAGE under the keys in DATABASE. The file is read as standard
    input: its name is the sender's too, and rpm prints it."""
    with package.open("rb") as stream:
        output = _tool(["rpmkeys", "--dbpath", str(database), "-Kv", "/proc/self/fd/0"], stdin=stream)
    lines = output.splitlines()[1:]
    return ([(m["what"], m["key"].lower(), m["result"].upper()) for line in lines if (m := _SIGNATURE.match(line))],
            [(m["what"].lower(), m["result"].upper()) for line in lines if (m := _DIGEST.match(line))])


def _trusted_rpm_key(wanted: set[str], work: Path, directory: Path) -> tuple[Path, str] | None:
    """(key file, the name on it) for the first of the WANTED key ids in the computer's key store:
    DIRECTORY, and the keys an administrator imported into rpm."""
    imported = work / "imported.asc"
    imported.write_text(_tool(["rpm", "-q", "gpg-pubkey", "--qf", "%{DESCRIPTION}\\n"]), encoding="utf-8")
    try:  # Fedora has three names for each key
        stored = sorted({path.resolve() for path in directory.iterdir()})
    except OSError:
        stored = []
    for path in [*stored, imported]:
        try:
            if not path.is_file() or not 0 < path.stat().st_size <= KEY_LIMIT:
                continue
        except OSError:
            continue
        listing = _tool(["gpg", "--batch", "--no-options", "--homedir", str(work / "gpg"), "--with-colons",
                         "--show-keys", str(path)])
        name, ids = "", set()
        for fields in [line.split(":") for line in listing.splitlines()] + [["pub"]]:
            if fields[0] == "pub":
                if name and any(key.endswith(one) for key in ids for one in wanted):
                    return path, name
                name, ids = "", set()
            elif fields[0] == "fpr" and len(fields) > 9:
                ids.add(fields[9].lower())
            elif fields[0] == "uid" and len(fields) > 9 and not name:
                name = re.sub(r"\\x([0-9a-f]{2})", lambda m: chr(int(m[1], 16)), fields[9])
    return None


def check_rpm(package: Path, keys: Path = RPM_KEYS) -> Signature:
    """Check an RPM's own signature against the keys this computer trusts."""
    with tempfile.TemporaryDirectory(prefix="luma-signature-") as temporary:
        work = Path(temporary)
        database = work / "rpm"
        for folder in (database, work / "gpg"):
            folder.mkdir(mode=0o700)
        signatures, digests = _rpm_check(database, package)
        if not signatures and not digests:
            return Signature()  # rpmkeys is missing, hangs or can't read it: nothing was checked
        damaged = any(result == "BAD" for _what, result in digests)
        if not signatures:
            return Signature(State.DAMAGED if damaged else State.UNSIGNED)
        if damaged or any(result == "BAD" for *_what, result in signatures):
            return Signature(State.BROKEN)
        found = _trusted_rpm_key({key for _what, key, _result in signatures}, work, keys)
        if found is None:
            return Signature(State.UNKNOWN_KEY)
        path, name = found
        _tool(["rpmkeys", "--dbpath", str(database), "--import", str(path)])
        signatures, digests = _rpm_check(database, package)
        if any(result == "BAD" for *_what, result in signatures):
            return Signature(State.BROKEN)
        good = [what.lower() for what, _key, result in signatures if result == "OK"]
        # A header signature covers the files through the header's checksum of them.
        whole = any(not what.startswith("header") for what in good) or ("payload", "OK") in digests
        return Signature(State.SIGNED, name) if good and whole else Signature(State.UNKNOWN_KEY)
