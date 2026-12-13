# SPDX-License-Identifier: Apache-2.0
"""Built-in Mod data refs: large Mod data as an OSTree commit on the OS remote.

A built-in Mod's manifest (/usr/share/luma/mods/builtin/<name>.json, written
by the image build and covered by the OS commit signature) names each data
set: the source package, the SHA-256 of every file, the ref it is published
on, and where it is checked out. This module makes the data commit the same
way on both sides, so the commit is byte-identical:

  * export (scripts/os/export-ostree.sh): from the data package's payload;
  * a device: from the files an older OS deployment still carries (offline,
    nothing downloaded) or by pulling the published ref.

The commit tree keeps the package's own paths and the OS policy's labels, so
its file objects are the very objects older OS commits already hold.

On a device, `ensure` checks the data out with hard links into the Mod's
state directory and points `current` at it only after every file's digest
matches the signed manifest. It runs for enabled Mods only (an
/etc/extensions/<name> link).

This file runs standalone too (export calls it from the source tree).
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BUILTIN = Path('/usr/share/luma/mods/builtin')
LOCAL_REF = 'luma-mod/{name}/{data}'
VAR = Path('/var')
ROOM = 256 << 20  # what a copy of Mod data leaves free
SYSROOT = Path('/sysroot')


class DataError(RuntimeError):
    pass


def run(*args, **kwargs):
    kwargs.setdefault('check', True)
    kwargs.setdefault('text', True)
    kwargs.setdefault('capture_output', True)
    try:
        return subprocess.run(list(args), **kwargs)
    except subprocess.CalledProcessError as error:
        raise DataError(f'{" ".join(args[:3])}: {(error.stderr or "").strip()[-400:]}') from None


def ostree(repo, *args, **kwargs):
    return run('ostree', f'--repo={repo}', *args, **kwargs)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def commit_args(manifest, data):
    """Everything but the tree that decides the commit checksum."""
    return [
        '--orphan',
        f'--timestamp=@{int(data["buildtime"])}',
        f'--subject={manifest["title"]} {data["name"]} {data["nevra"]}',
        '--body=',
        '--owner-uid=0', '--owner-gid=0',
        f'--add-metadata-string=org.projectluma.mod.id={manifest["id"]}',
        f'--add-metadata-string=org.projectluma.mod.data={data["name"]}',
        f'--add-metadata-string=org.projectluma.mod.data-package={data["nevra"]}',
        f'--add-metadata-string=org.projectluma.mod.data-header-sha256={data["header_sha256"]}',
        f'--add-metadata-string=org.projectluma.mod.data-root={data["package_root"]}',
        '--add-metadata=ostree.ref-binding=[' + ', '.join(f"'{ref}'" for ref in data['bound_refs']) + ']',
        f'--add-metadata-string=ostree.collection-binding={data["collection_id"]}',
    ]


def stage_tree(staging, data, source_dir, link):
    """staging/<package_root>/<file> for each manifest file, from source_dir,
    hard-linked when link is true. Directories are 0755 and files keep the
    package's modes (an OS checkout already has them)."""
    root = staging / data['package_root'].lstrip('/')
    root.mkdir(parents=True)
    directory = root
    while True:
        os.chmod(directory, 0o755)
        if directory == staging:
            break
        directory = directory.parent
    for item in data['files']:
        source, target = source_dir / item['name'], root / item['name']
        if link:
            os.link(source, target)
        else:
            shutil.copyfile(source, target)
            os.chmod(target, int(item['mode'], 8))
    return root


def write_commit(repo, staging, policy_root, manifest, data, extra=()):
    result = ostree(repo, 'commit', f'--tree=dir={staging}', f'--selinux-policy={policy_root}',
                    *commit_args(manifest, data), *extra)
    checksum = result.stdout.strip().splitlines()[-1]
    if len(checksum) != 64:
        raise DataError(f'ostree commit printed no checksum: {result.stdout[-200:]}')
    return checksum


def commit_metadata(repo, commit, key):
    result = ostree(repo, 'show', f'--print-metadata-key={key}', commit, check=False)
    return result.stdout.strip().strip("'") if result.returncode == 0 else ''


def verify_files(directory, data):
    for item in data['files']:
        path = directory / item['name']
        if not path.is_file() or path.stat().st_size != item['size'] or sha256(path) != item['sha256']:
            raise DataError(f'{path} does not match the signed manifest')


# Export side -----------------------------------------------------------------

def export_commit(argv):
    parser = argparse.ArgumentParser(prog='data_refs.py export')
    parser.add_argument('--repo', required=True)
    parser.add_argument('--manifest', required=True, help='mods-builtin.json from the build')
    parser.add_argument('--mod', required=True)
    parser.add_argument('--data', required=True)
    parser.add_argument('--rpm', required=True)
    parser.add_argument('--policy-root', required=True, help='image root whose SELinux policy labels the tree')
    parser.add_argument('--ref', required=True)
    parser.add_argument('--work', required=True)
    parser.add_argument('--reuse-repo', action='append', default=[], help='repositories to look in for this commit')
    args = parser.parse_args(argv)
    mods = json.loads(Path(args.manifest).read_text())
    manifest = next(mod for mod in mods if mod['name'] == args.mod)
    data = next(item for item in manifest['data'] if item['name'] == args.data)
    header = run('rpm', '-qp', '--nosignature', '--qf', '%{SHA256HEADER}', args.rpm).stdout.strip()
    if header != data['header_sha256']:
        raise DataError(f'{args.rpm} is not the package the image pinned ({data["nevra"]})')
    # The same package always makes the same commit: reuse one that exists.
    for repo in [args.repo, *args.reuse_repo]:
        head = ostree(repo, 'rev-parse', args.ref, check=False).stdout.strip()
        if head and commit_metadata(repo, head, 'org.projectluma.mod.data-header-sha256') == header:
            if repo != args.repo:
                ostree(args.repo, 'pull-local', '--untrusted', repo, head)
            print(head)
            return 0
    work = Path(tempfile.mkdtemp(prefix='mod-data-', dir=args.work))
    try:
        payload = work / 'payload'
        payload.mkdir()
        extract = subprocess.Popen(['rpm2cpio', args.rpm], stdout=subprocess.PIPE)
        subprocess.run(['cpio', '-idm', '--quiet', '--no-absolute-filenames'], stdin=extract.stdout,
                       cwd=payload, check=True)
        if extract.wait() != 0:
            raise DataError(f'rpm2cpio {args.rpm} failed')
        source = payload / data['package_root'].lstrip('/')
        verify_files(source, data)
        staging = work / 'tree'
        stage_tree(staging, data, source, link=True)
        for item in data['files']:
            os.chmod(staging / data['package_root'].lstrip('/') / item['name'], int(item['mode'], 8))
        checksum = write_commit(args.repo, staging, args.policy_root, manifest, data)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(checksum)
    return 0


# Device side -----------------------------------------------------------------

def booted_origin():
    status = json.loads(run('rpm-ostree', 'status', '--json').stdout)
    deployments = status.get('deployments', [])
    booted = next((item for item in deployments if item.get('booted')), deployments[0] if deployments else {})
    origin = booted.get('origin') or booted.get('container-image-reference') or ''
    remote, _, ref = origin.partition(':')
    return remote, ref, [item.get('checksum') for item in deployments if item.get('checksum')]


def published_ref(template, os_ref):
    # luma/<major>/<arch>/<channel>
    parts = os_ref.split('/')
    if len(parts) < 4 or parts[0] != 'luma':
        raise DataError(f'cannot name the data ref for OS ref {os_ref!r}')
    return template.format(major=parts[1], arch=parts[2], channel='/'.join(parts[3:]))


def stateroot_var():
    current = run('ostree', 'admin', '--print-current-dir').stdout.strip()
    # /sysroot/ostree/deploy/<stateroot>/deploy/<checksum>.<serial>
    parts = Path(current).parts
    index = parts.index('deploy')
    return Path(*parts[:index + 2]) / 'var'


def running_var():
    """/var as the system runs on it: the stateroot's own (hard links to the
    repository), unless /var is a subvolume or file system of its own."""
    var = stateroot_var()
    return var if os.path.samefile(var, VAR) else VAR


def checkout_data(repo, commit, root, target):
    """Hard links, or a copy where /var is not on the repository's mount."""
    try:
        ostree(repo, 'checkout', '-H', '--require-hardlinks', f'--subpath={root}', commit, str(target))
        return
    except DataError:
        shutil.rmtree(target, ignore_errors=True)
    rows = [line.split(None, 5) for line in ostree(repo, 'ls', '-R', commit, root).stdout.splitlines()]
    need = sum(int(row[3]) for row in rows if row[0].startswith('-'))
    free = shutil.disk_usage(target.parent).free
    if free < need + ROOM:
        raise DataError(f'no room for the Mod data: {need >> 20} MiB needed, {free >> 20} MiB free')
    ostree(repo, 'checkout', f'--subpath={root}', commit, str(target))


def enter_private_namespace():
    """Write the system repository and /var through one writable /sysroot
    mount, so checkouts are hard links (same mount) and nothing else on the
    system sees /sysroot writable."""
    if os.environ.get('LUMA_MOD_DATA_NS') == '1':
        run('mount', '-o', 'remount,rw', str(SYSROOT))
        # The stateroot's var is its own bind mount below /sysroot and link(2)
        # never crosses mounts (EXDEV). In this namespace only, drop that bind
        # so var paths reach the same directory through the /sysroot mount.
        # (os.path.ismount cannot see a bind mount from the same filesystem.)
        var = os.path.realpath(stateroot_var())
        with open('/proc/self/mountinfo') as mounts:
            if any(line.split()[4] == var for line in mounts):
                run('umount', var)
        return
    os.environ['LUMA_MOD_DATA_NS'] = '1'
    os.execvp('unshare', ['unshare', '--mount', '--propagation', 'private', '--',
                          sys.executable, *sys.argv])


def local_commit(repo, data, header_ref):
    head = ostree(repo, 'rev-parse', header_ref, check=False).stdout.strip()
    if head and commit_metadata(repo, head, 'org.projectluma.mod.data-header-sha256') == data['header_sha256']:
        return head
    return ''


def import_from_deployment(repo, manifest, data, deployments, var_root):
    """Rebuild the data commit from an OS commit that still carries the files
    (an update from a release with the data in /usr). Nothing is downloaded or
    copied: the files are hard links to objects the repository holds."""
    path = data.get('migrate_from_os_path')
    if not path:
        return ''
    for checksum in deployments:
        listing = ostree(repo, 'ls', checksum, f'{path}/{data["files"][0]["name"]}', check=False)
        if listing.returncode != 0:
            continue
        work = Path(tempfile.mkdtemp(prefix='.mod-data-', dir=var_root / 'tmp'))
        try:
            source = work / 'source'
            ostree(repo, 'checkout', '-H', f'--subpath={path}', checksum, str(source))
            verify_files(source, data)
            staging = work / 'tree'
            stage_tree(staging, data, source, link=True)
            return write_commit(repo, staging, '/', manifest, data, extra=('--link-checkout-speedup',))
        except DataError as error:
            print(f'luma-mod-data: {checksum[:12]}: {error}', file=sys.stderr)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return ''


def pull_published(repo, manifest, data, remote, os_ref):
    ref = published_ref(data['ref'], os_ref)
    ostree(repo, 'pull', remote, ref)
    head = ostree(repo, 'rev-parse', f'{remote}:{ref}').stdout.strip()
    if commit_metadata(repo, head, 'org.projectluma.mod.data-header-sha256') != data['header_sha256']:
        raise DataError(f'{remote}:{ref} is not the data this OS needs ({data["nevra"]})')
    return head


def ensure(name):
    manifest_path = BUILTIN / f'{name}.json'
    manifest = json.loads(manifest_path.read_text())
    if not os.path.lexists(manifest['layers']['sysext']['enable']):
        print(f'luma-mod-data: {name} is not enabled')
        return 0
    repo = SYSROOT / 'ostree/repo'
    var_root, var = stateroot_var(), running_var()
    remote, os_ref, deployments = booted_origin()
    with open(SYSROOT / 'ostree/lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for data in manifest['data']:
            checkout = var / data['checkout'].removeprefix('/var/')
            current = checkout / 'current'
            stamp = checkout / '.verified'
            if var != var_root:
                # Earlier versions checked out here, where the running /var hides it.
                shutil.rmtree(var_root / data['checkout'].removeprefix('/var/'), ignore_errors=True)
            header_ref = LOCAL_REF.format(name=name, data=data['name'])
            commit = local_commit(repo, data, header_ref)
            if commit and current.is_symlink() and os.readlink(current) == commit and \
                    stamp.is_file() and stamp.read_text().strip() == f'{commit} {data["header_sha256"]}':
                continue
            source = 'local'
            if not commit and remote:
                # The installer copies the published ref (offline from the medium).
                installed = ostree(repo, 'rev-parse', f'{remote}:{published_ref(data["ref"], os_ref)}',
                                   check=False).stdout.strip()
                if installed and commit_metadata(repo, installed, 'org.projectluma.mod.data-header-sha256') == \
                        data['header_sha256']:
                    commit, source = installed, 'installer'
            if not commit:
                commit, source = import_from_deployment(repo, manifest, data, deployments, var_root), 'deployment'
            if not commit:
                commit, source = pull_published(repo, manifest, data, remote, os_ref), f'{remote}'
            ostree(repo, 'refs', '--create', header_ref, '--force', commit, check=False)
            if ostree(repo, 'rev-parse', header_ref).stdout.strip() != commit:
                ostree(repo, 'reset', header_ref, commit)
            checkout.mkdir(parents=True, exist_ok=True)
            os.chmod(checkout, 0o755)
            target = checkout / commit
            if not target.is_dir():
                partial = checkout / f'.{commit}.partial'
                shutil.rmtree(partial, ignore_errors=True)
                checkout_data(repo, commit, data['package_root'], partial)
                verify_files(partial, data)
                os.rename(partial, target)
            else:
                verify_files(target, data)
            link = checkout / '.current.new'
            if os.path.lexists(link):
                os.unlink(link)
            os.symlink(commit, link)
            os.rename(link, current)
            stamp.write_text(f'{commit} {data["header_sha256"]}\n')
            for old in checkout.iterdir():
                if len(old.name) == 64 and old.name != commit and old.is_dir():
                    shutil.rmtree(old)
            print(f'luma-mod-data: {name} {data["name"]} {data["nevra"]} ready ({commit[:12]}, from {source})')
    return 0


def mod_units(manifest):
    """The Mod's own system and user units (unit files at the top of the
    sysext's vendor unit directories; links and drop-ins excluded)."""
    found = {'system': [], 'user': []}
    for path in manifest.get('units', []):
        for scope in ('system', 'user'):
            prefix = f'/usr/lib/systemd/{scope}/'
            if path.startswith(prefix) and '/' not in path[len(prefix):]:
                found[scope].append(path[len(prefix):])
    return found


def user_managers():
    result = run('loginctl', 'list-users', '--no-legend', check=False)
    return [line.split()[1] for line in result.stdout.splitlines() if len(line.split()) > 1]


def stop_units(manifest):
    """Removal stops the Mod's services before its layer leaves /usr: a unit
    whose files vanish under it keeps running otherwise."""
    units = mod_units(manifest)
    for user in user_managers():
        if units['user']:
            run('systemctl', '--user', f'--machine={user}@.host', 'stop', *units['user'], check=False)
    if units['system']:
        run('systemctl', 'stop', *units['system'], check=False)
    still = [unit for unit in units['system']
             if run('systemctl', 'is-active', '--quiet', unit, check=False).returncode == 0]
    if still:
        raise DataError(f'units still running: {", ".join(still)}')


def merge_enabled():
    """The built-in engine's merge: what is enabled, the system caches its
    inputs feed, then every service manager and bus reloads."""
    from luma_mods import builtin_engine
    builtin_engine.refresh()
    builtin_engine.reload_managers()


def remove(name, delete_data=False):
    """Stop the Mod's units, unmerge its layer, drop its data ref and data
    checkout. The person's own data (state directories) stays unless asked."""
    manifest = json.loads((BUILTIN / f'{name}.json').read_text())
    link = Path(manifest['layers']['sysext']['enable'])
    stop_units(manifest)
    if os.path.lexists(link):
        link.unlink()
    merge_enabled()
    # The repository and /var work need /sysroot writable: a private mount
    # namespace (the merge above had to happen in the host's).
    command = [sys.executable, os.path.abspath(__file__), 'drop-data', name]
    run(*command, *(['--delete-data'] if delete_data else []))
    print(f'luma-mod-data: {name} removed' + (' with its data' if delete_data else ''))
    return 0


def drop_data(name, delete_data=False):
    manifest = json.loads((BUILTIN / f'{name}.json').read_text())
    repo = SYSROOT / 'ostree/repo'
    var = running_var()
    with open(SYSROOT / 'ostree/lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        remote, os_ref, _ = booted_origin()
        for data in manifest['data']:
            ostree(repo, 'refs', '--delete', LOCAL_REF.format(name=name, data=data['name']), check=False)
            # A pull (or the installer's copy) leaves a remote-tracking ref that
            # would keep the objects too.
            if remote and os_ref:
                try:
                    ostree(repo, 'refs', '--delete', f'{remote}:{published_ref(data["ref"], os_ref)}', check=False)
                except DataError:
                    pass
            checkout = var / data['checkout'].removeprefix('/var/')
            shutil.rmtree(checkout, ignore_errors=True)
            # Its parent (/var/lib/luma/mods/<name>) only ever holds checkouts.
            stop, parent = var / 'lib/luma/mods', checkout.parent
            while parent != stop and stop in parent.parents:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        for path in manifest.get('runtime_files', {}):
            if path.startswith('/var/lib/'):
                target = var / path.removeprefix('/var/')
                if target.is_file() and not target.is_symlink():
                    target.unlink()
        if delete_data:
            for directory in manifest.get('state_directories', []):
                if directory.startswith('/var/'):
                    shutil.rmtree(var / directory.removeprefix('/var/'), ignore_errors=True)
    run('ostree', 'admin', 'cleanup', check=False)
    return 0


def enable(name):
    manifest = json.loads((BUILTIN / f'{name}.json').read_text())
    link = Path(manifest['layers']['sysext']['enable'])
    if not os.path.lexists(link):
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(manifest['layers']['sysext']['path'], link)
    merge_enabled()
    run(sys.executable, os.path.abspath(__file__), 'ensure', name)
    run('/usr/libexec/luma-mod-sysext-units', check=False)
    print(f'luma-mod-data: {name} enabled')
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['export']:
        return export_commit(argv[1:])
    parser = argparse.ArgumentParser(prog='luma-mod-data')
    parser.add_argument('command', choices=('ensure', 'enable', 'remove', 'drop-data'))
    parser.add_argument('names', nargs='*')
    parser.add_argument('--delete-data', action='store_true', help='remove: also delete the Mod\'s state directories')
    args = parser.parse_args(argv)
    if args.command != 'ensure' and not args.names:
        parser.error(f'{args.command} needs a Mod name')
    names = args.names or sorted(path.stem for path in BUILTIN.glob('*.json'))
    if args.command in ('ensure', 'drop-data'):
        enter_private_namespace()
    status = 0
    for name in names:
        try:
            if args.command == 'drop-data':
                drop_data(name, delete_data=args.delete_data)
            elif args.command == 'remove':
                remove(name, delete_data=args.delete_data)
            elif args.command == 'enable':
                enable(name)
            else:
                ensure(name)
        except (DataError, OSError, KeyError, StopIteration) as error:
            print(f'luma-mod-data: {name}: {error}', file=sys.stderr)
            status = 1
    return status


if __name__ == '__main__':
    raise SystemExit(main())
