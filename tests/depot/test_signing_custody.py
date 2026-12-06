# SPDX-License-Identifier: Apache-2.0
"""Actual filesystem custody controls; no signing key is used by these tests."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('publisher_control', SOURCE / 'scripts/depot/seal-signing-control.py')
control = importlib.util.module_from_spec(spec); spec.loader.exec_module(control)

@unittest.skipUnless(os.geteuid() == 0, 'root-owned custody checks require the qualified root builder')
class Custody(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='luma-publisher-custody-', dir='/root'))
        self.source = self.base / 'input'; self.source.mkdir(mode=0o700)
        (self.source / 'actual-object').write_bytes(b'immutable producer bytes\n')
        self.target = self.base / 'sealed'
        self.digest = control.seal(self.source, self.target, inputs=True)
    def tearDown(self): shutil.rmtree(self.base)
    def verify(self): return control.verify(self.target, self.digest, 'org.projectluma.signing-inputs/v1')
    def test_actual_snapshot_positive_and_no_overwrite(self):
        self.verify()
        with self.assertRaises(ValueError): control.seal(self.source, self.target, inputs=True)
    def test_empty_ostree_directories_preserved_and_required(self):
        other = self.base / 'with-empty'; other.mkdir(mode=0o700)
        (other / 'repo/tmp').mkdir(parents=True)
        (other / 'repo/config').write_text('[core]\nmode=archive\n')
        target = self.base / 'empty-sealed'
        digest = control.seal(other, target, inputs=True)
        control.verify(target, digest, 'org.projectluma.signing-inputs/v1')
        self.assertTrue((target / 'repo/tmp').is_dir())
        (target / 'repo/tmp').rmdir()
        with self.assertRaises(ValueError): control.verify(target, digest, 'org.projectluma.signing-inputs/v1')
    def test_changed_code_or_input_fails(self):
        (self.target / 'actual-object').write_bytes(b'execute stolen-key copy\n')
        with self.assertRaises(ValueError): self.verify()
    def test_changed_manifest_digest_fails(self):
        (self.target / control.MANIFEST).write_text('{}')
        with self.assertRaises(ValueError): self.verify()
    def test_undeclared_member_fails(self):
        (self.target / 'new-publisher.py').write_text('unreviewed code')
        with self.assertRaises(ValueError): self.verify()
    def test_symlink_member_fails(self):
        path = self.target / 'actual-object'; path.unlink(); path.symlink_to(self.source / 'actual-object')
        with self.assertRaises(ValueError): self.verify()
    def test_writable_parent_fails(self):
        self.base.chmod(0o770)
        with self.assertRaises(ValueError): self.verify()
    def test_wrong_owner_fails(self):
        os.chown(self.target / 'actual-object', 65534, 65534)
        with self.assertRaises(ValueError): self.verify()
    def test_missing_source_creates_no_snapshot(self):
        target = self.base / 'missing-sealed'
        with self.assertRaisesRegex(ValueError, 'existing non-symlink'):
            control.seal(self.base / 'missing', target, inputs=True)
        self.assertFalse(target.exists())
    def test_cli_source_symlink_rejected_before_snapshot(self):
        alias = self.base / 'source-alias'; alias.symlink_to(self.source, target_is_directory=True)
        target = self.base / 'alias-sealed'
        result = subprocess.run(['/usr/bin/python3', '-B', str(SOURCE / 'scripts/depot/seal-signing-control.py'),
                                 'seal-inputs', str(alias), str(target)], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(target.exists())
    def test_sealed_graph_resolves_both_desktop_architectures_and_profiles(self):
        target = self.base / 'graph-control'
        digest = control.seal(SOURCE, target, graph=True)
        control.verify(target, digest)
        path = target / 'scripts/os/lib/desktop_target.py'
        spec = importlib.util.spec_from_file_location('sealed_desktop_target', path)
        desktop = importlib.util.module_from_spec(spec); spec.loader.exec_module(desktop)
        self.assertTrue(desktop.profile(target, 'x86_64', 'full')['capabilities']['desktop'])
        preview = desktop.profile(target, 'aarch64', 'arm-preview')
        self.assertTrue(preview['capabilities']['desktop'])
        self.assertFalse(preview['capabilities']['windows_apps'])
        for name in ('desktop-targets.json', 'desktop-profiles.json'):
            sealed = target / 'config/os' / name
            self.assertEqual(sealed.read_bytes(), (SOURCE / 'config/os' / name).read_bytes())
            self.assertNotEqual(sealed.stat().st_ino, (SOURCE / 'config/os' / name).stat().st_ino)
        (target / 'config/os/desktop-profiles.json').unlink()
        with self.assertRaises(ValueError): control.verify(target, digest)

    def test_sealed_depot_control_lays_out_the_openh264_extension(self):
        target = self.base / 'depot-control'
        digest = control.seal(SOURCE, target)
        control.verify(target, digest)
        for architecture in ('x86_64', 'aarch64'):
            out = self.base / f'openh264-{architecture}'
            subprocess.run(['bash', str(target / 'scripts/depot/runtime/openh264-extension.sh'),
                            str(out), architecture, '44'], check=True, capture_output=True)
            metadata = (out / 'metadata').read_text()
            self.assertIn(f'ref=runtime/org.projectluma.Platform/{architecture}/44', metadata)
            self.assertIn('uri=https://ciscobinary.openh264.org/', metadata)

    def test_sealed_depot_control_lays_out_the_gtk3_theme_extensions(self):
        target = self.base / 'depot-theme-control'
        digest = control.seal(SOURCE, target)
        control.verify(target, digest)
        for name, main in (('Luma', 'gtk.css'), ('Luma-dark', 'gtk-dark.css')):
            out = self.base / f'gtk3theme-{name}'
            subprocess.run(['bash', str(target / 'scripts/depot/runtime/gtk3-theme-extension.sh'),
                            str(out), name], check=True, capture_output=True)
            self.assertIn(f'name=org.gtk.Gtk3theme.{name}', (out / 'metadata').read_text())
            self.assertEqual((out / 'files/gtk.css').read_bytes(),
                             (SOURCE / 'src/luma-shell-state' / main).read_bytes())
            for glyph in ('minus', 'maximize-2', 'x', 'chevron-down'):
                self.assertTrue((out / f'files/assets/lumaui-{glyph}-symbolic.svg').is_file())

    def test_existing_empty_input_directory_allowed(self):
        source = self.base / 'empty-input'; source.mkdir(mode=0o700)
        target = self.base / 'empty-input-sealed'
        digest = control.seal(source, target, inputs=True)
        control.verify(target, digest, 'org.projectluma.signing-inputs/v1')

    def test_sealed_graph_publisher_includes_and_runs_inherited_lock_helper(self):
        target = self.base / 'graph-lock-control'
        digest = control.seal(SOURCE, target, graph=True)
        control.verify(target, digest)
        relative = Path('scripts/os/lib/publication_lock_fds.py')
        self.assertEqual((target / relative).read_bytes(), (SOURCE / relative).read_bytes())
        self.assertNotEqual((target / relative).stat().st_ino, (SOURCE / relative).stat().st_ino)
        for dependency in ('config/os/media.env', 'config/os/keys/luma-update-graph.pub'):
            self.assertEqual((target / dependency).read_bytes(), (SOURCE / dependency).read_bytes())
            self.assertNotEqual((target / dependency).stat().st_ino, (SOURCE / dependency).stat().st_ino)
        root = self.base / 'publication'; (root / 'locks').mkdir(parents=True)
        with (root / 'locks/publish-nightly.lock').open('a') as stream:
            env = os.environ.copy()
            env.pop('LUMA_TARGET_ARCHITECTURE', None)
            env.update(LUMA_OS_ROOT=str(root), PYTHONDONTWRITEBYTECODE='1',
                       LUMA_OS_PUBLICATION_LOCK_FDS=json.dumps({'nightly': stream.fileno()}))
            result = subprocess.run(['bash', '-c',
                'set -euo pipefail; source "$1/scripts/os/lib/common.sh"; luma_os_publication_lock',
                'test', str(target)], env=env, pass_fds=(stream.fileno(),),
                capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
        # This dependency is included automatically by the graph role's whole
        # scripts/os selection; a missing or changed member invalidates custody.
        (target / relative).unlink()
        with self.assertRaises(ValueError): control.verify(target, digest)

if __name__ == '__main__': unittest.main()
