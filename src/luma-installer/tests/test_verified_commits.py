# SPDX-License-Identifier: Apache-2.0
"""A remembered signature check holds only for the files it was made on."""
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from luma_installer import native_app_roles as roles, verified_commits as verified

COMMIT = 'ab' + 'c' * 62
KEYS = frozenset({'F1'})


class Remembered(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='luma-verified-'))
        self.addCleanup(shutil.rmtree, self.base)
        self.repo = self.base / 'repo'
        self.objects = self.repo / 'objects/ab'
        self.objects.mkdir(parents=True)
        for path in (self.repo / 'config', self.repo / 'luma.trustedkeys.gpg',
                     self.objects / ('c' * 62 + '.commit'), self.objects / ('c' * 62 + '.commitmeta')):
            path.write_text(path.name)
        root = self.base / 'verified'; root.mkdir(); root.chmod(0o1777)
        self.keys = self.base / 'keys'; self.keys.mkdir()
        for name, value in (('ROOT', root), ('OWNER', os.getuid()), ('KEYRINGS', (self.keys,))):
            patcher = patch.object(verified, name, value); patcher.start(); self.addCleanup(patcher.stop)

    def files(self):
        return verified.evidence(self.repo, COMMIT)

    def known(self, **changes):
        values = {'commit': COMMIT, 'fingerprints': KEYS, 'now': None} | changes
        return verified.known(self.repo, values['commit'], self.files(), values['fingerprints'], values['now'])

    def remember(self, ends=0):
        return verified.remember(self.repo, COMMIT, self.files(), KEYS, ends)

    def test_the_answer_is_kept_for_this_commit_and_these_keys(self):
        self.assertFalse(self.known())
        self.assertTrue(self.remember())
        self.assertTrue(self.known())
        self.assertFalse(self.known(commit='ab' + 'd' * 62))
        self.assertFalse(self.known(fingerprints=frozenset({'F2'})))

    def test_anything_that_changes_asks_again(self):
        commit = self.objects / ('c' * 62 + '.commit')
        def edit(path): return lambda: path.write_text('other')
        def same_bytes(): commit.write_text(commit.name)
        def same_date():
            before = commit.stat()
            commit.write_text(commit.name); os.utime(commit, ns=(before.st_atime_ns, before.st_mtime_ns))
        def replaced():
            copy = commit.with_suffix('.new'); shutil.copy2(commit, copy); os.replace(copy, commit)
        for change in (edit(self.repo / 'config'), edit(self.repo / 'luma.trustedkeys.gpg'),
                       edit(self.objects / ('c' * 62 + '.commitmeta')), same_bytes, same_date, replaced,
                       edit(self.repo / 'other.trustedkeys.gpg'), edit(self.keys / 'revoked.gpg'),
                       lambda: (self.objects / ('c' * 62 + '.commitmeta')).unlink()):
            self.assertTrue(self.remember()); self.assertTrue(self.known())
            change()
            self.assertFalse(self.known())

    def test_a_change_during_the_check_is_not_remembered(self):
        files = self.files()
        (self.repo / 'config').write_text('gpg-verify=false')
        self.assertFalse(verified.remember(self.repo, COMMIT, files, KEYS))
        self.assertFalse(self.known())

    def test_a_signature_or_key_that_ends_is_checked_again_then(self):
        self.assertTrue(self.remember(ends=4102444800))
        self.assertTrue(self.known(now=4102444799))
        self.assertFalse(self.known(now=4102444800))
        self.assertFalse(self.known(now=0))  # a clock that went back proves nothing

    def test_a_folder_that_others_could_write_is_not_used(self):
        self.assertTrue(self.remember())
        own = verified.ROOT / str(os.getuid())
        own.chmod(0o770); self.assertFalse(self.known())
        own.chmod(0o700); self.assertTrue(self.known())
        verified.ROOT.chmod(0o777); self.assertFalse(self.known())
        verified.ROOT.chmod(0o1777)
        with patch.object(verified, 'OWNER', os.getuid() + 1): self.assertFalse(self.known())
        moved = self.base / 'moved'; own.rename(moved); own.symlink_to(moved)
        self.assertFalse(self.known()); self.assertFalse(self.remember())

    def test_without_the_folder_or_a_plain_commit_every_check_is_a_full_one(self):
        shutil.rmtree(verified.ROOT)
        self.assertFalse(self.remember()); self.assertFalse(self.known())
        (self.objects / ('c' * 62 + '.commit')).unlink()
        self.assertIsNone(self.files())

    def test_a_damaged_record_asks_again(self):
        self.assertTrue(self.remember())
        record, = (verified.ROOT / str(os.getuid())).iterdir()
        for text in ('', '[]', '{}', 'null', 'x' * 70000):
            record.write_text(text); self.assertFalse(self.known())


class Admission(Remembered):
    """verify_deployed_commit asks GnuPG once, and never keeps a refusal."""
    def verify(self, valid=True, **settings):
        from gi.repository import Gio
        calls = []
        class Repository:
            open = lambda *_: None
            get_path = lambda _: Gio.File.new_for_path(str(self.repo))
            remote_get_gpg_verify = lambda *_: (True, settings.get('gpg', True))
            remote_get_gpg_verify_summary = lambda *_: (True, True)
            def verify_commit_ext(_, commit, *rest):
                calls.append(commit)
                fields = [valid, False, False, False, False, next(iter(roles.SIGNING_FINGERPRINTS)), 0, 0, '', '', '', '',
                          next(iter(roles.SIGNING_FINGERPRINTS)), 0, 0]
                return SimpleNamespace(count_all=lambda: 1, get_all=lambda _: SimpleNamespace(unpack=lambda: fields))
        import gi; gi.require_version('OSTree', '1.0')
        from gi.repository import OSTree
        installation = SimpleNamespace(get_path=lambda: Gio.File.new_for_path(str(self.base)))
        with patch.object(OSTree.Repo, 'new', return_value=Repository()):
            roles.verify_deployed_commit(installation, None, commit=COMMIT)
        return len(calls)

    def test_gnupg_runs_once_per_commit(self):
        self.assertEqual([self.verify(), self.verify()], [1, 0])
        (self.repo / 'luma.trustedkeys.gpg').write_text('rotated')
        self.assertEqual(self.verify(), 1)

    def test_a_refusal_is_never_kept(self):
        for _ in range(2):
            with self.assertRaises(roles.RoleProblem): self.verify(valid=False)
        self.assertEqual(self.verify(), 1)

    def test_a_source_without_signature_checks_is_refused_even_when_remembered(self):
        self.verify()
        with self.assertRaises(roles.RoleProblem): self.verify(gpg=False)


if __name__ == '__main__': unittest.main()
