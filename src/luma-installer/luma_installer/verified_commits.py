# SPDX-License-Identifier: Apache-2.0
"""Remember that a deployed commit's signature was checked.

Checking one signature starts GnuPG several times and copies the source's keys.
Every service that asks which signed app is calling did that again for the same
commit. The answer only depends on files that change with an update: the
commit, its signatures, the repository's configuration and its keys. So the
answer is kept together with the identity of exactly those files, and any
difference (also a key's or a signature's end date) means a full check.

Who could write a false answer:
- An app in a sandbox cannot. The folder is below /run/flatpak, which Flatpak
  reserves for itself: it shares neither that path nor a parent of it with an
  app, whatever filesystem permission the app has.
- Another user of the computer cannot. The folder of each user belongs to that
  user, only that user can write in it, and both are checked at every use.
- A program of the same user outside a sandbox can, as it could always start
  its own copy of a service that asks. It was never what this check is for.

Without the folder (another distribution, an earlier Luma) nothing is
remembered and every check is a full one. It is in memory and gone at restart.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import time

ROOT = Path('/run/flatpak/luma-verified')
KEYRINGS = (Path('/usr/share/ostree/trusted.gpg.d'), Path('/etc/ostree/trusted.gpg.d'))
OWNER = 0  # of the shared folder
LIMIT = 65536


def _identity(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return [str(path)]
    # The change time cannot be set by anyone: a file that is replaced, edited
    # or given back its old date still differs here.
    return [str(path), info.st_dev, info.st_ino, info.st_mode, info.st_uid,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def evidence(repository, commit):
    """The identity of every file that decides about this commit's signature."""
    repository = Path(repository)
    stem = repository / 'objects' / commit[:2] / commit[2:]
    if not Path(f'{stem}.commit').is_file():
        return None  # not a plain object file: never remembered
    files = [repository / 'config', Path(f'{stem}.commit'), Path(f'{stem}.commitmeta')]
    files += sorted(repository.glob('*.trustedkeys.gpg'))
    for folder in KEYRINGS:
        files += [folder, *sorted(folder.glob('*'))]
    return [_identity(path) for path in files]


def _folder(create=False):
    """This user's own folder, or None."""
    try:
        root = ROOT.lstat()
        if not stat.S_ISDIR(root.st_mode) or root.st_uid != OWNER or not root.st_mode & stat.S_ISVTX:
            return None
        own = ROOT / str(os.getuid())
        if create:
            try:
                own.mkdir(mode=0o700)
            except FileExistsError:
                pass
        info = own.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        return None
    return own


def _record(folder, repository, commit):
    return folder / (hashlib.sha256(f'{repository}\0{commit}'.encode()).hexdigest() + '.json')


def known(repository, commit, files, fingerprints, now=None):
    """True when this commit was checked against exactly these files and keys."""
    folder = _folder() if files else None
    if folder is None:
        return False
    try:
        descriptor = os.open(_record(folder, repository, commit), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > LIMIT:
                return False
            record = json.loads(stream.read(LIMIT + 1))
        now = time.time() if now is None else now
        return (record['commit'] == commit and record['files'] == files
                and record['fingerprints'] == sorted(fingerprints)
                and record['checked'] <= now and (not record['ends'] or now < record['ends']))
    except (OSError, ValueError, KeyError, TypeError):
        return False


def remember(repository, commit, files, fingerprints, ends=0):
    """Keep a positive answer. FILES was read before the check; if anything
    changed since, the answer may belong to other files and is not kept."""
    if not files or evidence(repository, commit) != files:
        return False
    folder = _folder(create=True)
    if folder is None:
        return False
    target = _record(folder, repository, commit)
    temporary = target.with_name(f'.{secrets.token_hex(8)}')
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            json.dump({'commit': commit, 'files': files, 'fingerprints': sorted(fingerprints),
                       'checked': time.time(), 'ends': ends}, stream)
        os.replace(temporary, target)
        return True
    except OSError:
        temporary.unlink(missing_ok=True)
        return False
