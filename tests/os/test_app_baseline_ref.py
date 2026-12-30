#!/usr/bin/python3 -B
# SPDX-License-Identifier: Apache-2.0
"""The first-boot app bundles as a signed data commit beside the OS commit.

Real OSTree repositories, signatures and checkouts; only the app installation
and rpm-ostree's deployment list are stand-ins. Each case of a computer's first
boot is one test: installed from a medium, installed online, an image that
still carries the bundles, updated or rolled back before and after the first
boot finished, interrupted, and a damaged or foreign set.
"""
import base64
import configparser
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
LIBEXEC = REPO / 'image/luma-desktop/rootfs/usr/libexec'
UNITS = REPO / 'image/luma-desktop/rootfs/usr/lib/systemd/system'
OS_REF = 'luma/1/x86_64/nightly'
DATA_REF = 'luma/mods/1/x86_64/app-baseline/nightly'
TREE = 'usr/share/luma/app-baseline'
# The handoff refuses a state directory below a world-writable one.
# The data commit carries SELinux labels, so this folder's file system must take them (a container's own may not).
HOME = os.environ.get('LUMA_BASELINE_TEST_DIR', '/run')
sys.path.insert(0, str(REPO / 'src/luma-mods'))
from luma_mods import data_refs  # noqa: E402


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


handoff = load('luma_app_baseline', LIBEXEC / 'luma-app-baseline')
bundles = load('luma_app_baseline_bundles', LIBEXEC / 'luma-app-baseline-bundles')
installer = load('luma_app_baseline_install', LIBEXEC / 'luma-app-baseline-install')
REAL_STATE = handoff.STATE, bundles.VAR / bundles.STATE  # before the tests patch them
builder = load('app_baseline_ref', REPO / 'scripts/os/lib/app_baseline_ref.py')


def native():
    if os.geteuid() != 0 or not shutil.which('ostree') or not shutil.which('gpg'):
        return False
    try:
        import gi
        gi.require_version('OSTree', '1.0')
    except (ImportError, ValueError):
        return False
    return True


def ostree(*args):
    return subprocess.run(['ostree', *map(str, args)], check=True, capture_output=True, text=True).stdout.strip()


class Ref:
    def __init__(self, commit):
        self.commit = commit

    def get_commit(self):
        return self.commit


@unittest.skipUnless(native(), 'needs root, OSTree with its GObject binding, and gpg')
class FirstBoot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = Path(tempfile.mkdtemp(prefix='luma-keys-', dir='/run'))  # short: gpg-agent's socket lies below it
        cls.addClassCleanup(shutil.rmtree, cls.keys, ignore_errors=True)
        cls.key = {name: cls.make_key(name) for name in ('release', 'foreign')}

    @classmethod
    def make_key(cls, name):
        home = cls.keys / name
        home.mkdir(mode=0o700)
        gpg = ['gpg', '--homedir', str(home), '--batch', '--quiet']
        subprocess.run([*gpg, '--passphrase', '', '--quick-gen-key', f'Test {name}', 'rsa2048', 'sign', '1d'],
                       check=True, capture_output=True)
        listing = subprocess.run([*gpg, '--with-colons', '--list-keys'], check=True, capture_output=True, text=True)
        fingerprint = next(line.split(':')[9] for line in listing.stdout.splitlines() if line.startswith('fpr:'))
        (cls.keys / f'{name}.gpg').write_bytes(
            subprocess.run([*gpg, '--export'], check=True, capture_output=True).stdout)
        return fingerprint

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix='app-baseline-ref-', dir=HOME))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        # What the build publishes and what is on the new computer's disk.
        self.published, self.system = self.home / 'published', self.home / 'system'
        ostree('init', f'--repo={self.published}', '--mode=archive', '--collection-id=org.projectluma.OS')
        ostree('init', f'--repo={self.system}', '--mode=bare')
        for repo in (self.published, self.system):
            ostree('config', f'--repo={repo}', 'set', 'core.min-free-space-percent', '0')
        ostree('remote', 'add', f'--repo={self.system}', '--set=gpg-verify=true', '--set=gpg-verify-summary=true',
               f'--gpg-import={self.keys / "release.gpg"}', '--collection-id=org.projectluma.OS', 'luma',
               f'file://{self.published}')
        # Where the stateroot's var is and what the running system has at /var.
        stateroot = self.home / 'stateroot-var'
        var = self.separate_var(stateroot, self.home / 'var')
        self.state = var / bundles.STATE
        self.state.mkdir(mode=0o700, parents=True)
        self.os_folder = self.home / 'os-app-baseline'
        self.os_folder.mkdir()
        self.deployed, self.installed, self.calls, self.started, self.log = [], {}, [], [], []
        patches = [
            mock.patch.object(handoff, 'BASELINE', self.os_folder), mock.patch.object(handoff, 'STATE', self.state),
            mock.patch.object(handoff, 'BUNDLES', self.state / 'bundles'),
            mock.patch.object(handoff, 'BUNDLE_REFS', (self.system / 'refs', handoff.BUNDLE_REFS[1])),
            mock.patch.object(bundles, 'deployment_commits', lambda: self.deployed),
            mock.patch.object(bundles, 'run', self.admin),
            mock.patch.object(bundles, 'online', lambda: self.network),
            mock.patch.object(bundles, 'stateroot_var', lambda: stateroot), mock.patch.object(bundles, 'VAR', var),
            mock.patch.object(bundles, 'ostree', self.checkout),
        ]
        self.network = False
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    HARD_LINKS = real = True

    def separate_var(self, stateroot, var):
        """The ordinary layout: /var is the stateroot's var."""
        var.mkdir()
        stateroot.symlink_to(var)
        return var

    def checkout(self, repo, *args, **kwargs):
        return data_refs.ostree(repo, *args, **kwargs)

    def admin(self, *args, **_kwargs):
        self.assertIn(args, (('ostree', 'admin', 'cleanup'), ('ostree', 'prune', f'--repo={self.system}', '--refs-only')))
        ostree('prune', f'--repo={self.system}', '--refs-only')

    # The build side ---------------------------------------------------------

    def folder(self, name, marker='', extra=()):
        """An admitted baseline folder; MARKER makes another release's set."""
        root = self.home / name
        root.mkdir()
        shipping = json.loads((REPO / 'config/os/first-party-app-baseline.json').read_text())
        shipping['applications'] += list(extra)
        apps = shipping['applications']
        (root / 'shipping.json').write_text(json.dumps(shipping) + '\n')
        (root / 'roles.json').write_text(json.dumps({'schema': 'org.projectluma.first-party-app-roles/v1',
                                                     'roles': {app: 'signed-system-flatpak' for app in apps}}))
        config = configparser.ConfigParser()
        config.read(REPO / 'config/os/flatpak/luma.flatpakrepo')
        (root / 'luma-depot.gpg').write_bytes(base64.b64decode(config['Flatpak Repo']['GPGKey']))
        rows = []
        for ref in [f'runtime/{n}/x86_64/44' for n in sorted(handoff.RUNTIMES)] + [f'app/{a}/x86_64/beta' for a in apps]:
            body = (ref + marker).encode()
            digest = hashlib.sha256(body).hexdigest()
            (root / f'{digest}.flatpak').write_bytes(body)
            rows.append({'ref': ref, 'commit': digest, 'sha256': digest, 'bytes': len(body), 'file': f'{digest}.flatpak'})
        (root / 'manifest.json').write_text(json.dumps({
            'schema': 'org.projectluma.offline-app-baseline/v1', 'architecture': 'x86_64', 'selection_scope': 'os-shipping',
            'shipping_contract_sha256': handoff.digest(root / 'shipping.json'),
            'role_contract_sha256': handoff.digest(root / 'roles.json'),
            'public_key_sha256': handoff.digest(root / 'luma-depot.gpg'), 'bundles': rows}) + '\n')
        return root

    def data_commit(self, folder, sign='release', ref=DATA_REF, validate=True):
        arguments = ['export', '--repo', self.published, '--baseline', folder, '--arch', 'x86_64', '--policy-root',
                     self.home, '--ref', ref, '--collection-id', 'org.projectluma.OS', '--bind-ref',
                     'luma/mods/1/x86_64/app-baseline/beta', '--timestamp', '@1765500000', '--work', self.home]
        admit = contextlib.nullcontext() if validate else mock.patch.object(builder, 'admit', lambda *_: None)
        with admit:
            code, out, error = self.tool(*arguments)
        self.assertEqual(code, 0, error)
        return self.publish(out.strip(), ref, sign)

    def publish(self, commit, ref, sign='release'):
        if sign:
            subprocess.run(['ostree', 'gpg-sign', f'--repo={self.published}', f'--gpg-homedir={self.keys / sign}',
                            commit, self.key[sign]], check=True, capture_output=True)
        ostree('refs', f'--repo={self.published}', f'--create={ref}', '--force', commit)
        ostree('summary', f'--repo={self.published}', '--update', f'--gpg-sign={self.key["release"]}',
               f'--gpg-homedir={self.keys / "release"}')
        return commit

    def os_commit(self, folder, inline=False, sign='release'):
        """An OS release: the inventory of FOLDER, or the old layout with the bundles."""
        tree = Path(tempfile.mkdtemp(prefix='os-tree-', dir=self.home))
        target = tree / TREE
        target.mkdir(parents=True)
        for path in folder.iterdir():
            if inline or path.suffix != '.flatpak':
                shutil.copyfile(path, target / path.name)
        commit = ostree('commit', f'--repo={self.published}', '--orphan', f'--tree=dir={tree}', '--owner-uid=0',
                        '--owner-gid=0', f'--add-metadata=ostree.ref-binding=["{OS_REF}"]',
                        '--add-metadata-string=ostree.collection-binding=org.projectluma.OS')
        return self.publish(commit, OS_REF, sign)

    def tool(self, *arguments):
        out, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(error):
            code = builder.main([str(item) for item in arguments])
        return code, out.getvalue(), error.getvalue()

    def place(self, os_commit, source=None, key='release'):
        return self.tool('place', '--repo', self.system, '--source', source or self.published, '--os-commit', os_commit,
                         '--os-ref', OS_REF, '--remote', 'luma', '--key', self.keys / f'{key}.gpg')

    # The computer -----------------------------------------------------------

    def install_os(self, commit, folder, inline=False):
        """Deploy COMMIT: its objects and its /usr/share/luma/app-baseline."""
        ostree('pull-local', f'--repo={self.system}', self.published, commit)
        ostree('refs', f'--repo={self.system}', f'--create=luma:{OS_REF}', '--force', commit)
        self.deployed.insert(0, commit)
        ostree('refs', f'--repo={self.system}', f'--create=ostree/0/1/{len(self.deployed)}', commit)
        for path in list(self.os_folder.iterdir()):
            path.unlink()
        for path in folder.iterdir():
            if inline or path.suffix != '.flatpak':
                shutil.copyfile(path, self.os_folder / path.name)

    def new_system(self, folder, with_apps=True):
        data = self.data_commit(folder)
        commit = self.os_commit(folder)
        self.install_os(commit, folder)
        if with_apps:
            code, _out, error = self.place(commit)
            self.assertEqual(code, 0, error)
        return data

    def start(self, unit, *options):
        """systemd starting one of the helper's units: the helper's own code."""
        self.started.append(unit)
        report = self.log.append
        if unit == handoff.PREPARE:
            bundles.prepare(self.system, bundles.state_directory(), 'luma', 'x86_64', report)
            return True  # 'not yet' is no failed unit
        if unit == handoff.FETCH:
            bundles.fetch(self.system, bundles.state_directory(), 'luma', OS_REF, 'x86_64', report)
            return True
        bundles.cleanup(self.system, bundles.state_directory(), 'x86_64')
        return True

    def boot(self, install=None, wait=None):
        """luma-app-baseline's run(), without Flatpak."""
        def put(path, key, row):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row['sha256'])
            self.calls.append(row['ref'])
            self.installed[row['ref']] = Ref(row['commit'])
            return self.installed[row['ref']]

        def offline(_seconds):
            raise TimeoutError('waiting for a network')
        marker = self.state / 'installed-v1.json'
        source = handoff.BASELINE if marker.exists() else handoff.bundle_source(
            lambda: self.started.append('login'), self.start, wait or offline)
        result = handoff.handoff(
            source, self.state, 'x86_64', lambda: dict(self.installed), lambda ref, name: None,
            lambda root, rows: {row['ref']: (install or put)(root / row['file'], root / 'luma-depot.gpg', row) for row in rows},
            historical=source != handoff.BASELINE)
        handoff.release_bundles(self.start)
        return result

    def install_apps(self, fail=None):
        """luma-app-baseline-install in the new system, before anything started."""
        test, lines, flushed = self, [], []

        class Flatpaks:
            repository = 'the new system'

            def __init__(self, key, jobs, unpacked):
                test.assertTrue(key.is_file())
                test.assertGreaterEqual(jobs(), 1)
                self.unpacked = unpacked

            def installed(self):
                return dict(test.installed)

            def verify(self, ref, name):
                test.assertEqual(ref, test.installed[name])

            def install(self, root, rows):
                for row in rows:
                    test.assertEqual(hashlib.sha256((root / row['file']).read_bytes()).hexdigest(), row['sha256'])
                    self.unpacked(row)
                    if fail:
                        raise fail
                    test.installed[row['ref']] = Ref(row['commit'])
                return dict(test.installed)

        def program(command):
            state = bundles.new_system_state()
            if command == 'prepare':
                return 0 if bundles.prepare(self.system, state, 'luma', 'x86_64', self.log.append, list) else 75
            bundles.cleanup(self.system, state, 'x86_64', ('ostree', 'prune', f'--repo={self.system}', '--refs-only'))
            return 0
        deploy = self.home / 'deploy'
        (deploy / 'luma').mkdir(parents=True, exist_ok=True)
        if not (deploy / 'luma/var').is_symlink():
            (deploy / 'luma/var').symlink_to(self.home / 'stateroot-var')
        with mock.patch.object(handoff, 'Flatpaks', Flatpaks), mock.patch.object(bundles, 'DEPLOY', deploy), \
                mock.patch.object(installer.platform, 'machine', lambda: 'x86_64'):
            try:
                result = installer.install(vars(handoff), program, lambda _repo, on: flushed.append(on), lines.append)
            finally:
                self.assertIn(flushed, ([], [False, True]), 'the installed system flushes as it always does')
        return result, lines

    def test_the_installer_leaves_the_first_start_nothing_to_do(self):
        folder = self.folder('baseline')
        data = self.new_system(folder)
        result, lines = self.install_apps()
        self.assertEqual(result, 'installed')
        self.assert_all_installed(folder)
        total = sum(row['bytes'] for row in json.loads((folder / 'manifest.json').read_text())['bundles'])
        self.assertEqual((lines[0], lines[-1]), (f'progress 0 {total}', f'progress {total} {total}'))
        self.assertEqual((self.refs(), self.bundle_objects(), (self.state / 'bundles').exists()), ([], set(), False))
        self.assertNotEqual(subprocess.run(['ostree', 'show', f'--repo={self.system}', data],
                                           capture_output=True).returncode, 0)
        self.assertEqual(self.install_apps(), ('already there', []))
        removed = next(ref for ref in self.installed if ref.startswith('app/'))
        del self.installed[removed]
        self.assertEqual(self.boot(), 'already-handed-off')
        self.assertEqual((self.started, self.calls), ([], []))
        self.assertNotIn(removed, self.installed)

    def test_what_the_installer_could_not_finish_the_first_start_does(self):
        folder = self.folder('baseline')
        self.new_system(folder)
        with self.assertRaisesRegex(OSError, 'full'):
            self.install_apps(OSError('the disk is full'))
        self.assertTrue(self.refs())
        self.assertFalse((self.state / 'installed-v1.json').exists())
        self.assertEqual(self.boot(), 'completed')
        self.assert_all_installed(folder)
        self.assertEqual(self.refs(), [])

    def test_the_installer_uses_no_unsigned_or_missing_set(self):
        folder = self.folder('baseline')
        self.new_system(folder, with_apps=False)
        with self.assertRaisesRegex(RuntimeError, 'no complete set'):
            self.install_apps()
        commit = self.data_commit(self.folder('foreign', ' foreign'), sign='foreign')
        ostree('pull-local', f'--repo={self.system}', self.published, commit)
        ostree('refs', f'--repo={self.system}', f'--create=luma:{DATA_REF}', '--force', commit)
        with self.assertRaisesRegex(RuntimeError, 'no complete set'):
            self.install_apps()
        self.assertEqual(self.installed, {})

    def refs(self):
        return [ref for ref in ostree('refs', f'--repo={self.system}').split() if 'app-baseline' in ref]

    def bundle_objects(self):
        commits = ostree('refs', f'--repo={self.system}').split()
        return {name for ref in commits for name in builder.files(self.system, ref) if name.endswith('.flatpak')}

    def assert_all_installed(self, folder):
        manifest = json.loads((folder / 'manifest.json').read_text())
        self.assertEqual({ref: value.commit for ref, value in self.installed.items()},
                         {row['ref']: row['commit'] for row in manifest['bundles']})

    def test_install_from_a_medium_needs_no_network_and_leaves_nothing_behind(self):
        folder = self.folder('baseline')
        data = self.new_system(folder)
        self.assertFalse(any(self.os_folder.glob('*.flatpak')))
        objects = set(self.system.glob('objects/*/*.file'))
        self.assertEqual(self.boot(), 'completed')
        self.assert_all_installed(folder)
        self.assertEqual(self.started, [handoff.PREPARE, handoff.CLEANUP])
        self.assertFalse((self.state / 'bundles').exists())
        self.assertEqual(self.refs(), [])
        self.assertEqual(self.bundle_objects(), set())
        self.assertLess(len(set(self.system.glob('objects/*/*.file'))), len(objects))
        self.assertNotEqual(subprocess.run(['ostree', 'show', f'--repo={self.system}', data],
                                           capture_output=True).returncode, 0)

    def test_checkout_takes_no_space_where_it_can(self):
        self.new_system(self.folder('baseline'))
        self.assertTrue(self.start(handoff.PREPARE))
        links = {path.stat().st_nlink > 1 for path in (self.state / 'bundles').glob('*.flatpak')}
        self.assertEqual(links, {self.HARD_LINKS or not self.real})

    def test_a_copy_needs_room(self):
        data = self.new_system(self.folder('baseline'))
        size = sum(path.stat().st_size for path in (self.home / 'baseline').iterdir())
        self.assertEqual(bundles.checkout_bytes(self.system, data), size)
        full = mock.Mock(free=bundles.ROOM + size - 1)
        with mock.patch.object(bundles.shutil, 'disk_usage', lambda _path: full):
            self.start(handoff.PREPARE)
            self.assertEqual((self.state / 'bundles').exists(), self.HARD_LINKS)
            self.assertFalse((self.state / '.bundles.partial').exists())
            self.assertTrue(self.refs(), 'the set stays for the next try')
            full.free += 1
            self.assertEqual(self.boot(), 'completed')

    def test_online_install_without_the_ref_downloads_it_after_the_login_screen(self):
        folder = self.folder('baseline')
        self.new_system(folder, with_apps=False)
        self.network = True
        self.assertEqual(self.boot(), 'completed')
        self.assert_all_installed(folder)
        self.assertEqual(self.started, [handoff.PREPARE, 'login', handoff.FETCH, handoff.CLEANUP])
        self.assertEqual(self.refs(), [])

    def test_no_set_and_no_network_waits_and_tries_again(self):
        folder = self.folder('baseline')
        self.new_system(folder, with_apps=False)
        waits = []

        def network_appears(seconds):
            waits.append(seconds)
            self.network = len(waits) == 3
        self.assertEqual(self.boot(wait=network_appears), 'completed')
        self.assertEqual(waits, [handoff.RETRY] * 3)
        self.assert_all_installed(folder)

    def test_an_image_that_still_carries_the_bundles_uses_them(self):
        folder = self.folder('baseline')
        self.install_os(self.os_commit(folder, inline=True), folder, inline=True)
        self.assertEqual(self.boot(), 'completed')
        self.assert_all_installed(folder)
        self.assertEqual(self.started, [])

    def test_update_before_the_first_boot_finished_uses_the_set_on_the_disk(self):
        old, new = self.folder('old'), self.folder('new', ' newer')
        self.new_system(old)

        def interrupted(path, key, row):
            if len(self.installed) == 5:
                raise RuntimeError('power loss')
            self.installed[row['ref']] = Ref(row['commit'])
            return self.installed[row['ref']]
        with self.assertRaises(RuntimeError):
            self.boot(interrupted)
        self.assertTrue(self.refs())
        self.data_commit(new)
        self.install_os(self.os_commit(new), new)
        self.assertEqual(self.boot(), 'completed')
        self.assert_all_installed(old)
        self.assertEqual(len(self.calls), len(self.installed) - 5)
        self.assertNotIn(handoff.FETCH, self.started)
        self.assertEqual(self.refs(), [])

    def test_update_from_a_release_that_carried_the_bundles_uses_the_old_commit(self):
        old, new = self.folder('old', extra=sorted(handoff.RETIRED)), self.folder('new', ' newer')
        self.install_os(self.os_commit(old, inline=True), old, inline=True)
        self.data_commit(new)
        self.install_os(self.os_commit(new), new)
        self.assertEqual(self.boot(), 'completed')
        self.assertIn('an OS commit on this disk', self.log[-1])
        self.assertNotIn(handoff.FETCH, self.started)
        retired = [ref for ref in self.installed if ref.split('/')[1] in handoff.RETIRED]
        self.assertEqual(retired, [])
        self.assertFalse((self.state / 'bundles').exists())
        # The old deployment stays whole for a rollback.
        self.assertTrue(bundles.carries_bundles(self.system, self.deployed[1]))

    def test_update_and_rollback_after_the_first_boot_start_nothing(self):
        old, new = self.folder('old'), self.folder('new', ' newer')
        self.new_system(old)
        self.boot()
        removed = next(ref for ref in self.installed if ref.startswith('app/'))
        del self.installed[removed]
        before = dict(self.installed)
        self.started.clear(), self.calls.clear()
        self.data_commit(new)
        self.network = True
        for commit, folder, inline in ((self.os_commit(new), new, False), (self.os_commit(old, inline=True), old, True)):
            self.install_os(commit, folder, inline)
            self.assertEqual(self.boot(), 'already-handed-off')
        self.assertEqual((self.started, self.calls, self.installed), ([], [], before))
        self.assertEqual(self.refs(), [])

    def test_interrupted_first_boot_resumes_from_its_checkout(self):
        folder = self.folder('baseline')
        self.new_system(folder)

        def interrupted(path, key, row):
            raise RuntimeError('power loss')
        with self.assertRaises(RuntimeError):
            self.boot(interrupted)
        self.assertTrue((self.state / 'bundles/manifest.json').is_file())
        with self.assertRaisesRegex(bundles.DataError, 'not installed yet'):
            bundles.cleanup(self.system, self.state, 'x86_64')
        self.assertTrue(self.refs())
        self.assertEqual(self.boot(), 'completed')
        self.assert_all_installed(folder)

    def test_a_damaged_checkout_is_replaced_or_removed(self):
        folder = self.folder('a')
        self.new_system(folder)
        self.assertTrue(bundles.prepare(self.system, self.state, 'luma', 'x86_64', self.log.append))
        def damage():
            path = next((self.state / 'bundles').glob('*.flatpak'))
            path.unlink()
            path.write_bytes(b'damaged')
        damage()
        self.assertTrue(bundles.prepare(self.system, self.state, 'luma', 'x86_64', self.log.append))
        damage()
        bundles.drop_refs(self.system, 'x86_64')
        self.assertFalse(bundles.prepare(self.system, self.state, 'luma', 'x86_64', self.log.append))
        self.assertFalse((self.state / 'bundles').exists())

    def test_a_system_that_finished_on_an_older_image_drops_a_leftover_ref(self):
        folder = self.folder('baseline')
        self.new_system(folder)
        handoff.finish(self.state, 'a' * 64, {})
        self.assertEqual(self.boot(), 'already-handed-off')
        self.assertEqual(self.started, [handoff.CLEANUP])
        self.assertEqual((self.refs(), self.calls), ([], []))

    def test_unsigned_foreign_and_incomplete_sets_are_never_used(self):
        folder = self.folder('baseline')
        short = self.folder('short', ' short')
        next(short.glob('*.flatpak')).unlink()
        for name, commit in (('unsigned', self.data_commit(folder, sign=None)),
                             ('foreign', self.data_commit(self.folder('foreign', ' foreign'), sign='foreign')),
                             ('incomplete', self.data_commit(short, validate=False))):
            with self.subTest(name):
                ostree('pull-local', f'--repo={self.system}', self.published, commit)
                ostree('refs', f'--repo={self.system}', f'--create=luma:{DATA_REF}', '--force', commit)
                with self.assertRaises(TimeoutError):
                    self.boot()
                self.assertFalse((self.state / 'bundles').exists())
                self.assertEqual(self.calls, [])

    def test_an_unsigned_old_deployment_is_never_used(self):
        old, new = self.folder('old'), self.folder('new', ' newer')
        self.install_os(self.os_commit(old, inline=True, sign=None), old, inline=True)
        self.install_os(self.os_commit(new), new)
        with self.assertRaises(TimeoutError):
            self.boot()
        self.assertEqual(self.calls, [])

    def test_a_damaged_set_is_downloaded_again(self):
        folder = self.folder('baseline')
        self.new_system(folder)
        row = json.loads((folder / 'manifest.json').read_text())['bundles'][0]
        for path in self.system.glob('objects/*/*.file'):
            if path.read_bytes() == (folder / row['file']).read_bytes():
                path.write_bytes(b'x' * row['bytes'])
        with self.assertRaises(TimeoutError):
            self.boot()
        self.assertEqual(self.calls, [])
        self.assertTrue(self.refs(), 'without a network nothing is deleted')
        self.network = True
        self.assertEqual(self.boot(), 'completed')
        self.assert_all_installed(folder)

    # Builders ---------------------------------------------------------------

    def test_builders_stop_without_the_set_the_commit_names(self):
        folder, other = self.folder('baseline'), self.folder('other', ' other')
        commit = self.os_commit(folder)
        self.install_os(commit, folder)
        self.assertEqual(self.place(commit)[0], 1, 'missing')
        self.data_commit(other)
        code, _out, error = self.place(commit)
        self.assertEqual(code, 1)
        self.assertIn('is not the one OS commit', error)
        self.data_commit(folder, sign=None)
        self.assertEqual(self.place(commit)[0], 1, 'unsigned')
        self.data_commit(folder, sign='foreign')
        self.assertEqual(self.place(commit)[0], 1, 'signed by another key')
        self.assertEqual(self.refs(), [])
        self.assertEqual(ostree('remote', 'list', f'--repo={self.system}'), 'luma')

    def test_builders_accept_the_set_and_an_older_commit_that_carries_it(self):
        folder = self.folder('baseline')
        data = self.new_system(folder)
        self.assertEqual(self.refs(), [f'luma:{DATA_REF}'])
        self.assertEqual(ostree('rev-parse', f'--repo={self.system}', f'luma:{DATA_REF}'), data)
        old = self.os_commit(folder, inline=True)
        self.install_os(old, folder, inline=True)
        self.assertEqual(self.place(old)[:2], (0, 'carried\n'))

    def test_medium_and_publication_check(self):
        folder = self.folder('baseline')
        data, commit = self.data_commit(folder), self.os_commit(folder)
        check = ('check', '--repo', self.published, '--os-commit', commit)
        self.assertEqual(self.tool(*check, '--os-ref', OS_REF)[:2], (0, data + '\n'))
        self.assertEqual(self.tool(*check, '--data-commit', 'unlisted')[0], 1)
        ostree('refs', f'--repo={self.published}', '--delete', DATA_REF)
        self.assertEqual(self.tool(*check, '--os-ref', OS_REF)[0], 1)
        old = self.os_commit(folder, inline=True)
        self.assertEqual(self.tool('check', '--repo', self.published, '--os-commit', old, '--data-commit', 'unlisted')[:2],
                         (0, 'carried\n'))

    def test_the_same_baseline_keeps_its_commit(self):
        folder = self.folder('baseline')
        first = self.data_commit(folder)
        self.assertEqual(self.data_commit(folder), first)
        self.assertNotEqual(self.data_commit(self.folder('next', ' next')), first)

    def test_an_incomplete_folder_is_never_exported(self):
        folder = self.folder('baseline')
        next(folder.glob('*.flatpak')).unlink()
        with self.assertRaises(AssertionError):
            self.data_commit(folder)

    def test_the_os_folder_is_the_inventory_only(self):
        folder = self.folder('baseline')
        self.install_os(self.os_commit(folder), folder)
        handoff.validate(self.os_folder, 'x86_64', inventory_only=True)
        with self.assertRaises((ValueError, OSError)):
            handoff.validate(self.os_folder, 'x86_64')
        with self.assertRaises(ValueError):
            handoff.validate(folder, 'x86_64', inventory_only=True)


@unittest.skipUnless(native(), 'needs root, ostree, gpg and the OSTree introspection')
class SeparateSubvolume(FirstBoot):
    """Every case again where /var is a subvolume of its own (Fedora's automatic
    btrfs layout): it hides the stateroot's var and takes no hard links."""
    HARD_LINKS = False

    def separate_var(self, stateroot, var):
        stateroot.mkdir()
        btrfs = subprocess.run(['stat', '-f', '-c', '%T', str(self.home)], capture_output=True, text=True).stdout
        self.real = btrfs.strip() == 'btrfs'
        if self.real:
            subprocess.run(['btrfs', 'subvolume', 'create', str(var)], check=True, capture_output=True)
        else:
            var.mkdir()
        self.addCleanup(lambda: self.assertFalse(any(stateroot.iterdir()), 'written below the hidden folder'))
        return var

    def checkout(self, repo, *args, **kwargs):
        """link(2) says EXDEV; without a real second one here this stands in for it."""
        if '--require-hardlinks' in args and not self.real:
            raise data_refs.DataError('ostree checkout: hardlinking: Invalid cross-device link')
        return data_refs.ostree(repo, *args, **kwargs)


@unittest.skipUnless(native(), 'needs root, ostree, gpg and the OSTree introspection')
class SeparateFileSystem(SeparateSubvolume):
    """The same on a file system of its own; LUMA_BASELINE_TEST_VAR names a folder on a real one."""

    def separate_var(self, stateroot, var):
        stateroot.mkdir()
        other = os.environ.get('LUMA_BASELINE_TEST_VAR')
        self.real = bool(other)
        if self.real:
            folder = tempfile.mkdtemp(prefix='app-baseline-var-', dir=other)
            self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
            self.assertNotEqual(os.stat(folder).st_dev, os.stat(self.home).st_dev)
            var = Path(folder)
        else:
            var.mkdir()
        self.addCleanup(lambda: self.assertFalse(any(stateroot.iterdir()), 'written below the hidden folder'))
        return var


class Contracts(unittest.TestCase):
    """What the units and the release scripts promise, read from the source."""

    def settings(self, path):
        return dict(line.split('=', 1) for line in path.read_text().splitlines() if '=' in line and line[0] != '#')

    def test_only_the_download_unit_has_a_network(self):
        for name in (handoff.PREPARE, handoff.CLEANUP):
            self.assertEqual(self.settings(UNITS / name).get('PrivateNetwork'), 'yes', name)
        self.assertNotIn('PrivateNetwork', self.settings(UNITS / handoff.FETCH))
        dropin = (UNITS / 'luma-app-baseline.service.d/10-luma-os-handoff.conf').read_text()
        self.assertNotIn('PrivateNetwork', dropin)
        self.assertNotIn('ReadWritePaths', dropin)

    def test_the_helper_units_follow_the_completion_marker(self):
        marker = '/var/lib/luma/app-baseline/installed-v1.json'
        self.assertEqual(self.settings(UNITS / handoff.PREPARE)['ConditionPathExists'], '!' + marker)
        self.assertEqual(self.settings(UNITS / handoff.FETCH)['ConditionPathExists'], '!' + marker)
        self.assertEqual(self.settings(UNITS / handoff.CLEANUP)['ConditionPathExists'], marker)
        for name in (handoff.PREPARE, handoff.FETCH):
            self.assertEqual(self.settings(UNITS / name)['SuccessExitStatus'], '75')
        self.assertIn('NOT_YET = 75', (LIBEXEC / 'luma-app-baseline-bundles').read_text())
        for name in (handoff.PREPARE, handoff.FETCH, handoff.CLEANUP):
            self.assertNotIn('[Install]', (UNITS / name).read_text(), 'only luma-app-baseline starts them')

    def test_the_installers_install_the_apps(self):
        atlas = (REPO / 'config/install/atlas/interactive-defaults.ks').read_text()
        gate = (REPO / 'tests/os/gate/luma-gate.ks.in').read_text()
        program = LIBEXEC / 'luma-app-baseline-install'
        self.assertTrue(os.access(program, os.X_OK))
        for text in (atlas, gate):
            self.assertIn('/usr/libexec/' + program.name, text)
        section = next(part for part in atlas.split('%end') if program.name in part)
        self.assertNotIn('--erroronfail', section, 'the first start completes what is missing')
        self.assertLess(atlas.index('Mod data $data_ref from'), atlas.index(program.name))
        # The remote, its key and its trust are final before the apps' commit is checked.
        self.assertLess(atlas.index('atlas: updates follow'), atlas.index(program.name))

    def test_every_image_builder_places_the_set(self):
        for name in ('scripts/devices/build-rpi5-disk-image.sh', 'scripts/devices/build-titan2e-sd-image.sh',
                     'scripts/mobile/build-phone-userdata.sh'):
            call = (REPO / name).read_text().split('app_baseline_ref.py" place ', 1)[1].split('\necho ', 1)[0]
            self.assertIn('|| fail "', ' '.join(call.split()), name)
        for name in ('export-ostree.sh', 'sign-prepared-export.sh', 'publish-channel.sh', 'promote-channel.sh',
                     'build-staff-media.sh', 'gate.sh'):
            self.assertTrue('luma_os_app_baseline_check "$' in (REPO / 'scripts/os' / name).read_text(), name)

    def test_names_agree(self):
        self.assertEqual(builder.data_ref(OS_REF), DATA_REF)
        self.assertEqual(bundles.REF_TEMPLATE.format(major=1, arch='x86_64', channel='nightly'), DATA_REF)
        self.assertEqual('/' + TREE, bundles.TREE)
        self.assertEqual(builder.TREE, bundles.TREE)
        self.assertEqual(builder.KIND, bundles.KIND)
        self.assertEqual(*REAL_STATE)


if __name__ == '__main__':
    unittest.main()
