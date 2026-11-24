#!/usr/bin/env python3
"""Verify a pinned, successful native toolkit artifact before reuse in UI CI."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--architecture', required=True, choices=['x86_64', 'aarch64'])
p.add_argument('--output', type=Path, default=Path('build'))
p.add_argument('--providers-only', action='store_true', help='Reuse only unchanged GTK, Adwaita and fonts before rebuilding the platform')
p.add_argument('--run-id', type=int, help='Admit a successful toolkit cohort from this exact source revision')
a = p.parse_args()
# Temporary bring-up bootstrap: expired artifacts fail closed and require a
# new successful matching toolkit cohort with refreshed run/archive receipts.
# Whole-archive digests are GitHub's retained upload identities, not rebuild hashes.
artifacts = {
    'aarch64': (14790669597, '90459561742553a8d12af4b90bba47d3b6e2c9ccfb55d2110e27cbc9ba5e1052'),
    'x86_64': (14790109863, '8cd53f75919d088b8304cd88f63abc449c3b0c27f81892dbd1a6989895825fd1'),
}
run = 45112493484
source = '6159b0c7ea39682355f04444b1a118c3709365c8'
merge = source
repo = 'SimplyLuma/luma'
# Interim cohort (GitHub Actions unavailable): built by tools/interim/ci.py on
# luma-build (x86_64) and in its ARM VM (aarch64) from `commit`, the providers
# reused from the pinned GitHub run above and the platform rebuilt. Admitted only
# from interim CI's own run directory (LUMA_INTERIM_TOOLKIT, mounted read-only),
# through the record digests pinned here: {'commit': SHA, 'records': {arch: sha256}}.
# The next GitHub cohort pin replaces it (interim = None).
interim = None
interim_mode = bool(interim) and not a.providers_only and not a.run_id
# Apply the same verified source and consumed-pin checks to the pinned whole
# toolkit and explicitly selected runs. Unrelated application pins may advance.
if not a.providers_only and not interim_mode:
    a.run_id = a.run_id or run
def api(path):
    for attempt in range(3):
        try:
            return json.loads(subprocess.check_output(['gh', 'api', f'repos/{repo}/{path}'], timeout=90))
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))
if a.run_id:
    assert not a.providers_only, 'select one admission mode'
    run = a.run_id
if interim_mode:
    import os
    import shutil
    root = Path(os.environ.get('LUMA_INTERIM_TOOLKIT', ''))
    assert os.environ.get('LUMA_INTERIM_TOOLKIT') and root.is_dir(), 'interim toolkit cohort: interim CI artifacts not mounted (LUMA_INTERIM_TOOLKIT)'
    source = interim['commit']
    assert len(source) == 40 and all(c in '0123456789abcdef' for c in source)
    merge = source
    run_dir = root / source
    body = (run_dir / f'toolkit-cohort-{a.architecture}.json').read_bytes()
    record_sha256 = hashlib.sha256(body).hexdigest()
    assert record_sha256 == interim['records'][a.architecture], 'interim toolkit record digest mismatch'
    cohort = json.loads(body)
    assert cohort['schema'] == 'org.projectluma.interim-toolkit-cohort/v1', 'interim toolkit record schema'
    assert cohort['commit'] == source and cohort['architecture'] == a.architecture, 'interim toolkit record identity mismatch'
    ci = json.loads((run_dir / 'ci.json').read_text())
    jobs = [job for job in ci['jobs'] if job['name'] == cohort['job']]
    assert ci['commit'] == source and len(jobs) == 1, 'interim toolkit job not in its run'
    assert jobs[0].get('result', {}).get('status') == 'pass', 'interim toolkit job did not pass'
    assert jobs[0]['result'].get('cohort_record_sha256') == record_sha256, 'interim toolkit record is not its run\'s'
    subprocess.run(['git', '-c', f'safe.directory={Path.cwd()}', 'merge-base', '--is-ancestor', source, 'HEAD'], check=True)
else:
    record = api(f'actions/runs/{run}')
    if a.run_id:
        source = record['head_sha']
        assert len(source) == 40 and all(c in '0123456789abcdef' for c in source)
        merge = source
        subprocess.run(['git', '-c', f'safe.directory={Path.cwd()}', 'merge-base', '--is-ancestor', source, 'HEAD'], check=True)
    assert record['conclusion'] == 'success' and record['head_sha'] == source, 'toolkit run identity/result mismatch'
    if a.run_id:
        assert record['path'] == '.github/workflows/desktop-toolkit.yml' and record['name'] == 'Native desktop toolkit'
# Provider recipes and inputs must still match the successful source revision.
paths = ['config/desktop/inputs.env', 'scripts/os/build-desktop-toolkit.sh',
         'scripts/packages/build-gtk4.sh', 'scripts/packages/build-libadwaita.sh',
         'scripts/packages/build-luma-developer-platform.sh', 'scripts/packages/build-figtree-fonts.sh',
         'scripts/packages/run-in-rpm-builder.sh', 'scripts/packages/fetch-source-rpm.sh',
         'patches/gtk4', 'patches/libadwaita', 'src/luma-platform',
         'packaging/rpm/luma-developer-platform.spec', 'scripts/fonts',
         'packaging/fontconfig', 'packaging/rpm/google-figtree-fonts.spec',
         'assets/icon-theme/Prairie/symbolic/actions/lumaui-*.svg', 'LICENSE.md', 'scripts/packages/spec-release.sh',
         'tests/toolkit-native']
if a.run_id or interim_mode:
    paths.remove('config/desktop/inputs.env')
if a.providers_only:
    paths = ['scripts/packages/build-gtk4.sh', 'scripts/packages/build-libadwaita.sh',
             'scripts/packages/build-figtree-fonts.sh', 'scripts/packages/run-in-rpm-builder.sh',
             'scripts/packages/fetch-source-rpm.sh', 'scripts/packages/spec-release.sh',
             'patches/gtk4', 'patches/libadwaita', 'scripts/fonts', 'packaging/fontconfig',
             'packaging/rpm/google-figtree-fonts.spec', 'LICENSE.md']
if a.providers_only or a.run_id or interim_mode:
    def values(body):
        return dict(line.split('=', 1) for line in body.splitlines() if line and not line.startswith('#') and '=' in line)
    prior = values(subprocess.check_output(['git', '-c', f'safe.directory={Path.cwd()}', 'show', f'{source}:config/desktop/inputs.env'], text=True))
    current = values(Path('config/desktop/inputs.env').read_text())
    keys = [key for key in prior if key.startswith(('GTK4_', 'LIBADWAITA_', 'FIGTREE_', 'FEDORA_RPM_BUILD_CONTAINER') + (() if a.providers_only else ('LUMA_DEVELOPER_PLATFORM_',)))]
    assert keys and all(prior[key] == current.get(key) for key in keys), 'toolkit provider pin changed'
reviewed_driver_equivalence = {}
if a.providers_only or a.run_id or interim_mode:
    # These exact driver edits leave the already-built provider payloads and
    # pinned compiler inputs unchanged. All unlisted changes still fail closed.
    equivalence = json.loads(Path('config/os/desktop-toolkit-provider-driver-equivalence.json').read_text())
    changed = subprocess.check_output(['git', '-c', f'safe.directory={Path.cwd()}', 'diff', '--name-only', source, 'HEAD', '--', *paths], text=True).splitlines()
    for name in changed:
        reviewed = (equivalence['reviewed_driver_changes'] if equivalence['source_revision'] == source
                    else equivalence.get('additional_sources', {}).get(source, {}))
        row = reviewed[name]
        old = subprocess.check_output(['git', '-c', f'safe.directory={Path.cwd()}', 'show', f'{source}:{name}'])
        assert hashlib.sha256(old).hexdigest() == row['from_sha256']
        assert hashlib.sha256(Path(name).read_bytes()).hexdigest() == row['to_sha256']
        reviewed_driver_equivalence[name] = row
    paths = [name for name in paths if name not in reviewed_driver_equivalence]
subprocess.run(['git', '-c', f'safe.directory={Path.cwd()}', 'diff', '--exit-code', source, 'HEAD', '--', *paths], check=True)
if interim_mode:
    # Every file of the run's upload, byte for byte as its record lists it; nothing else.
    stored = run_dir / cohort['artifact']
    listed = cohort['files']
    present = {str(path.relative_to(stored)) for path in stored.rglob('*') if path.is_file() or path.is_symlink()}
    assert present == set(listed), 'interim toolkit upload differs from its record'
    a.output.mkdir(parents=True, exist_ok=True)
    for name, expected in sorted(listed.items()):
        path = stored / name
        assert not path.is_symlink() and '..' not in Path(name).parts, 'unsafe interim toolkit member'
        assert hashlib.file_digest(path.open('rb'), 'sha256').hexdigest() == expected, f'interim toolkit {name} checksum mismatch'
        target = a.output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
    receipt_source = (a.output / 'SOURCE-REVISION').read_text().strip()
    assert receipt_source == source, 'interim toolkit source receipt mismatch'
    run, artifact_id, digest = f'interim-{source[:12]}', None, record_sha256
else:
    if a.run_id:
        candidates = api(f'actions/runs/{run}/artifacts?per_page=100')['artifacts']
        selected = [row for row in candidates if row['name'] == f'desktop-toolkit-{a.architecture}']
        assert len(selected) == 1, 'ambiguous toolkit artifact'
        artifact_id = selected[0]['id']
        digest = selected[0]['digest'].removeprefix('sha256:')
        assert len(digest) == 64 and all(c in '0123456789abcdef' for c in digest)
    else:
        artifact_id, digest = artifacts[a.architecture]
    metadata = api(f'actions/artifacts/{artifact_id}')
    assert not metadata['expired'], 'bootstrap toolkit expired; build/check a new toolkit cohort and refresh its pinned receipts'
    assert metadata['name'] == f'desktop-toolkit-{a.architecture}'
    assert metadata['workflow_run']['id'] == run and metadata['digest'] == f'sha256:{digest}'
    a.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile() as archive:
        for attempt in range(3):
            archive.seek(0)
            archive.truncate()
            try:
                subprocess.run(['gh', 'api', f'repos/{repo}/actions/artifacts/{artifact_id}/zip'], stdout=archive, check=True, timeout=300)
                break
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))
        archive.seek(0)
        assert hashlib.file_digest(archive, 'sha256').hexdigest() == digest, 'toolkit archive checksum mismatch'
        archive.seek(0)
        with zipfile.ZipFile(archive) as z:
            for entry in z.infolist():
                path = Path(entry.filename)
                assert not path.is_absolute() and '..' not in path.parts, 'unsafe archive member'
                assert ((entry.external_attr >> 16) & 0o170000) != 0o120000, 'archive symlink refused'
            # The original upload glob also retained build work directories. These
            # are covered by the archive digest but are not admitted providers.
            for entry in z.infolist():
                if not any(part.startswith('work.') for part in Path(entry.filename).parts):
                    z.extract(entry, a.output)
    receipt_source = (a.output / 'SOURCE-REVISION').read_text().strip()
    if receipt_source != source:
        # Pull-request workflows build GitHub's test merge rather than head_sha.
        # Reuse only when that exact commit directly includes the recorded head
        # and has the identical complete tree; base-only changes fail closed.
        assert record['event'] == 'pull_request', 'toolkit source receipt mismatch'
        assert len(receipt_source) == 40 and all(c in '0123456789abcdef' for c in receipt_source)
        receipt_commit = api(f'git/commits/{receipt_source}')
        source_commit = api(f'git/commits/{source}')
        assert source in [parent['sha'] for parent in receipt_commit['parents']], 'toolkit merge head mismatch'
        assert receipt_commit['tree']['sha'] == source_commit['tree']['sha'], 'toolkit merge source tree mismatch'
merge = receipt_source
covered = set()
for manifest in a.output.glob('packages/**/SHA256SUMS'):
    for line in manifest.read_text().splitlines():
        expected, name = line.split(maxsplit=1)
        path = (manifest.parent / name.lstrip('*')).resolve()
        assert path.is_relative_to(a.output.resolve()), 'manifest path escapes output'
        assert hashlib.file_digest(path.open('rb'), 'sha256').hexdigest() == expected, str(path)
        covered.add(path)
rpms = {path.resolve() for path in a.output.glob('packages/**/*.rpm')}
assert rpms and rpms == covered, 'uncovered toolkit RPM or missing checksum entry'
if a.providers_only:
    import shutil
    platform = a.output / 'packages/luma-developer-platform'
    if platform.exists():
        shutil.rmtree(platform)
    (a.output / 'SOURCE-REVISION').unlink()
    (a.output / 'REUSED-TOOLKIT-PROVIDERS.json').write_text(json.dumps({'run': run, 'source': source, 'receipt_source': merge, 'artifact_id': artifact_id, 'archive_sha256': digest, 'platform_reused': False, 'reviewed_driver_equivalence': reviewed_driver_equivalence}, indent=2) + '\n')
print(f'Admitted {len(rpms)} checked {a.architecture} toolkit RPMs from successful run {run}')
