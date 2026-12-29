# SPDX-License-Identifier: Apache-2.0
import importlib.util
import marshal
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts/os/lib/prepare_python_bytecode.py'

spec = importlib.util.spec_from_file_location('prepare_python_bytecode', SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class BytecodeTests(unittest.TestCase):
    def run_sample(self, directory):
        env = dict(os.environ, PYTHONPATH=directory, PYTHONDONTWRITEBYTECODE='1')
        return subprocess.run([sys.executable, '-v', '-c', 'import sample;print(sample.value)'],
                              env=env, text=True, capture_output=True, check=True)

    def test_cache_is_valid_for_the_time_the_export_gives(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'sample.py'
            source.write_text('value = 41\n')
            subprocess.run([sys.executable, str(SCRIPT), directory], check=True, capture_output=True)
            cache = Path(importlib.util.cache_from_source(str(source)))
            # Checked by time and size, so an import does not read the source.
            self.assertEqual(struct.unpack('<III', cache.read_bytes()[4:16]), (0, 0, source.stat().st_size))
            os.utime(source, (0, 0))
            result = self.run_sample(directory)
            self.assertEqual(result.stdout.strip(), '41')
            self.assertNotIn('bytecode is stale', result.stderr)
            self.assertNotIn(f'code object from {source}', result.stderr)
            # A development overlay changes the source.
            source.write_text('value = 42\n')
            self.assertEqual(self.run_sample(directory).stdout.strip(), '42')

    def test_only_existing_caches_outside_the_named_folders(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('cached', 'plain'):
                (root / f'{name}.py').write_text('value = 1\n')
            cache = Path(importlib.util.cache_from_source(str(root / 'cached.py')))
            cache.parent.mkdir()
            cache.write_bytes(b'stale')
            (root / 'template.py').write_text('value = {{ this }} is no Python\n')
            self.assertEqual(module.prepare([root]), 1)
            self.assertEqual([path.name for path in cache.parent.iterdir()], [cache.name])
            self.assertEqual(struct.unpack('<III', cache.read_bytes()[4:16])[1], 0)
            self.assertEqual(module.prepare([], [root]), 2)

    def test_a_layer_directory_names_the_places_its_files_take(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'usr/lib/sample.py'
            source.parent.mkdir(parents=True)
            source.write_text('def where():\n    return 1\n')
            cache = Path(importlib.util.cache_from_source(str(source)))
            cache.parent.mkdir()
            cache.write_bytes(b'stale')
            self.assertEqual(module.prepare([directory], top=directory), 1)
            self.assertEqual(marshal.loads(cache.read_bytes()[16:]).co_filename, '/usr/lib/sample.py')

    def test_folders_are_the_packages_own(self):
        # Fedora's sysconfig answers with /usr/local for site-packages: 2300 modules were left out.
        folders = module.python_folders()
        self.assertIn(f'/usr/lib/python{sys.version_info[0]}.{sys.version_info[1]}/site-packages', folders)
        self.assertFalse([folder for folder in folders if folder.startswith('/usr/local')])


if __name__ == '__main__':
    unittest.main()
