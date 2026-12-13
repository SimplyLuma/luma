#!/usr/bin/python3 -B
# SPDX-License-Identifier: Apache-2.0
"""The first-boot app bundles as one signed data commit beside the OS commit.

The OS commit carries the offline app baseline's inventory
(/usr/share/luma/app-baseline without the *.flatpak files); the whole folder is
the data commit on luma/mods/<major>/<arch>/app-baseline/<channel>. A computer
reads it once, at its first boot, so it is on the installer medium and in the
device images and never part of an update.

  export  write (or reuse) the data commit of an admitted baseline folder.
  check   the data commit belongs to the OS commit and is complete. Prints
          "carried" when the OS commit still has the bundles itself.
  place   copy it, signature checked, into a system repository an image
          builder fills. Used by every builder; a missing, unsigned or
          different data commit is an error.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

TREE = '/usr/share/luma/app-baseline'
KIND = 'app-baseline'
CONTRACTS = ('manifest.json', 'shipping.json', 'roles.json', 'luma-depot.gpg')
KIND_KEY, MANIFEST_KEY = 'org.projectluma.mod.kind', 'org.projectluma.app-baseline.manifest-sha256'


class BaselineError(RuntimeError):
    pass


def ostree(*args, check=True, binary=False):
    result = subprocess.run(['ostree', *map(str, args)], capture_output=True, text=not binary)
    if check and result.returncode != 0:
        detail = result.stderr.decode(errors='replace') if binary else result.stderr
        raise BaselineError(f'ostree {args[0]}: {detail.strip()[-400:]}')
    return result


def rev_parse(repo, name):
    return ostree('rev-parse', f'--repo={repo}', name, check=False).stdout.strip()


def metadata(repo, commit, key):
    result = ostree('show', f'--repo={repo}', f'--print-metadata-key={key}', commit, check=False)
    return result.stdout.strip().strip("'") if result.returncode == 0 else ''


def data_ref(os_ref):
    """luma/<major>/<arch>/<channel> -> its app baseline ref."""
    parts = os_ref.split('/')
    if len(parts) != 4 or parts[0] != 'luma':
        raise BaselineError(f'cannot name the app baseline ref of {os_ref!r}')
    return f'luma/mods/{parts[1]}/{parts[2]}/{KIND}/{parts[3]}'


def files(repo, commit):
    """name -> size of the folder's files in a commit; empty without the folder."""
    listing = ostree('ls', '-R', f'--repo={repo}', commit, TREE, check=False)
    found = {}
    for line in listing.stdout.splitlines() if listing.returncode == 0 else ():
        mode, _uid, _gid, size, path = line.split(None, 4)
        if mode.startswith('-'):
            found[path.rsplit('/', 1)[1]] = int(size)
    return found


def manifest(repo, commit):
    body = ostree('cat', f'--repo={repo}', commit, f'{TREE}/manifest.json', binary=True).stdout
    return hashlib.sha256(body).hexdigest(), json.loads(body)


def carried(repo, os_commit):
    """The OS commit has the bundles itself (built before the data commit)."""
    found = files(repo, os_commit)
    if 'manifest.json' not in found:
        raise BaselineError(f'OS commit {os_commit} has no app baseline inventory')
    return any(name.endswith('.flatpak') for name in found)


def check(repo, os_commit, data_commit, os_repo=None):
    """DATA_COMMIT is the whole set the OS commit's inventory names."""
    pinned, _document = manifest(os_repo or repo, os_commit)
    if metadata(repo, data_commit, KIND_KEY) != KIND:
        raise BaselineError(f'{data_commit} is not an app baseline commit')
    digest, document = manifest(repo, data_commit)
    if digest != pinned or metadata(repo, data_commit, MANIFEST_KEY) != pinned:
        raise BaselineError(f'app baseline {data_commit} is not the one OS commit {os_commit} names '
                            f'({digest[:12]}, expected {pinned[:12]})')
    found = files(repo, data_commit)
    expected = {row['file']: row['bytes'] for row in document['bundles']}
    if set(found) != set(expected) | set(CONTRACTS) or any(found[name] != size for name, size in expected.items()):
        raise BaselineError(f'app baseline {data_commit} is incomplete')


def export(args):
    admit(args.baseline, args.arch)
    digest = hashlib.sha256((args.baseline / 'manifest.json').read_bytes()).hexdigest()
    # The same folder keeps its commit: nothing new to store, serve or sign.
    for repo in (args.repo, *args.reuse_repo):
        head = rev_parse(repo, args.ref)
        if head and metadata(repo, head, MANIFEST_KEY) == digest and metadata(repo, head, KIND_KEY) == KIND:
            if repo != args.repo:
                ostree('pull-local', f'--repo={args.repo}', '--untrusted', repo, head)
            return head
    work = Path(tempfile.mkdtemp(prefix='app-baseline-', dir=args.work))
    try:
        folder = work / 'tree' / TREE.lstrip('/')
        folder.mkdir(parents=True)
        for directory in (folder, *list(folder.parents)[:len(Path(TREE).parts) - 1]):
            directory.chmod(0o755)
        subprocess.run(['cp', '--reflink=auto', '--no-preserve=all', '-t', folder,
                        *sorted(args.baseline.iterdir())], check=True)
        for path in folder.iterdir():
            path.chmod(0o644)
        admit(folder, args.arch)
        bindings = ', '.join(f"'{ref}'" for ref in sorted({args.ref, *args.bind_ref}))
        result = ostree('commit', f'--repo={args.repo}', '--orphan', f'--tree=dir={work / "tree"}',
                        f'--selinux-policy={args.policy_root}', '--owner-uid=0', '--owner-gid=0',
                        f'--timestamp={args.timestamp}', f'--subject=Luma first-boot apps {digest[:12]}', '--body=',
                        f'--add-metadata-string={KIND_KEY}={KIND}', f'--add-metadata-string={MANIFEST_KEY}={digest}',
                        f'--add-metadata=ostree.ref-binding=[{bindings}]',
                        f'--add-metadata-string=ostree.collection-binding={args.collection_id}')
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return result.stdout.strip().splitlines()[-1]


def admit(folder, architecture):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import app_baseline
    app_baseline.baseline.validate(folder, architecture)


def place(args):
    """Into the repository of a new system, filed under the system's remote."""
    if carried(args.repo, args.os_commit):
        return 'carried'
    ref, temporary, problems = data_ref(args.os_ref), 'luma-app-baseline-source', []
    for source in args.source:
        url = source if source.startswith(('https://', 'http://')) else 'file://' + os.path.realpath(source)
        ostree('remote', 'delete', f'--repo={args.repo}', '--if-exists', temporary)
        try:
            ostree('remote', 'add', f'--repo={args.repo}', '--set=gpg-verify=true', '--set=gpg-verify-summary=false',
                   f'--gpg-import={args.key}', temporary, url)
            ostree('pull', f'--repo={args.repo}', temporary, ref)
            commit = rev_parse(args.repo, f'{temporary}:{ref}')
            check(args.repo, args.os_commit, commit)
            ostree('refs', f'--repo={args.repo}', f'--create={args.remote}:{ref}', '--force', commit)
            return f'{args.remote}:{ref} {commit}'
        except BaselineError as error:
            problems.append(f'{source}: {error}')
        finally:
            ostree('refs', f'--repo={args.repo}', '--delete', f'{temporary}:{ref}', check=False)
            ostree('remote', 'delete', f'--repo={args.repo}', '--if-exists', temporary, check=False)
    raise BaselineError(f'no first-boot apps for OS commit {args.os_commit} ({ref}): ' + '; '.join(problems))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    one = commands.add_parser('export')
    one.add_argument('--repo', required=True)
    one.add_argument('--baseline', type=Path, required=True)
    one.add_argument('--arch', choices=('x86_64', 'aarch64'), required=True)
    one.add_argument('--policy-root', required=True, help='image root whose SELinux policy labels the files')
    one.add_argument('--ref', required=True)
    one.add_argument('--bind-ref', action='append', default=[], help='the same ref on another channel')
    one.add_argument('--collection-id', required=True)
    one.add_argument('--timestamp', required=True)
    one.add_argument('--reuse-repo', action='append', default=[])
    one.add_argument('--work', required=True)
    two = commands.add_parser('check')
    two.add_argument('--repo', required=True)
    two.add_argument('--os-commit', required=True)
    two.add_argument('--os-repo', help='repository with the OS commit, when not --repo')
    two.add_argument('--data-commit', help='default: the head of the ref beside --os-ref')
    two.add_argument('--os-ref')
    three = commands.add_parser('place')
    three.add_argument('--repo', required=True)
    three.add_argument('--source', action='append', required=True, help='repository path or URL, tried in order')
    three.add_argument('--os-commit', required=True)
    three.add_argument('--os-ref', required=True)
    three.add_argument('--remote', required=True)
    three.add_argument('--key', required=True, help='the OS release key; nothing else is trusted')
    args = parser.parse_args(argv)
    try:
        if args.command == 'export':
            print(export(args))
        elif args.command == 'place':
            print(place(args))
        elif carried(args.os_repo or args.repo, args.os_commit):
            print('carried')
        else:
            data_commit = args.data_commit or rev_parse(args.repo, data_ref(args.os_ref or ''))
            if not data_commit:
                raise BaselineError(f'{args.repo} has no {data_ref(args.os_ref)}; '
                                    f'OS commit {args.os_commit} carries only the inventory')
            check(args.repo, args.os_commit, data_commit, args.os_repo)
            print(data_commit)
    except (BaselineError, ValueError, OSError, KeyError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
