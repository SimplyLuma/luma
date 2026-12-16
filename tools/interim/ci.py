#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""Interim CI on luma-build while GitHub Actions is unavailable.

  ci.py run --commit SHA [--base SHA]     source checks + package builds for SHA
  ci.py toolkit --commit SHA              an interim toolkit cohort built from SHA
  ci.py cohort-pin --commit SHA [--write F] [--partial]  the "interim" pin for that cohort
  ci.py record --commit SHA --job NAME --status pass|fail
  ci.py show --commit SHA

`run` reproduces the pull-request checks of ci/workflows:
  - Source checks: every `run:` step of source-checks.yml (tool installs and
    `uses:` actions excepted), in a Fedora image with the same tools;
  - Desktop packages, Native desktop components and Native desktop UI: the
    jobs whose `paths` filters match the change base..SHA, with the matrices
    their own selectors print (desktop-package-matrix.py, desktop-ui-matrix.py),
    each in a fresh checkout inside the workflow's pinned Fedora image, with
    LUMA_RPM_BUILDER_DIRECT=1, under luma-heavy. A workflow or action edit
    selects no build here (interim jobs use their own steps), except changed
    run steps of desktop-packages.yml;
  - package-check/<package>/<arch>: every other package the change touches
    (package_check_jobs) is built by its own recipe the same way, so its %check
    runs, with its Luma build dependencies staged from the pinned builds. A
    touched package with no recipe or an unpinned dependency fails; only
    PACKAGE_CHECK_SKIP is exempt.
x86_64 jobs run here. aarch64 jobs are written out as pending; ci-arm.sh runs
them in the Mac's native ARM VM and records them. A change to the toolkit cohort's
inputs (desktop-toolkit.yml paths) fails admission until a cohort built from it is
pinned: `toolkit` builds that cohort from a branch commit as the workflow's
incremental dispatch does (GTK, Adwaita and fonts reused from the pinned GitHub run,
authenticated by its archive digest; the platform rebuilt), or, when a release moved a
GTK, Adwaita or font pin, as its full build does, on both CPUs, and writes
ARTIFACTS/<sha>/toolkit-cohort-<arch>.json: the commit, tree, image, steps, the
reused providers' receipt and the SHA-256 of every uploaded file. merge-branch.sh
builds it from a release commit that moves a toolkit package and pins those record
digests in config/os/desktop-toolkit-cohort.json ("interim") on top; admission takes
the cohort only from this run directory, mounted read-only in every job.

Artifacts land in ARTIFACTS/<sha>/<artifact name>/ with the paths the GitHub
upload kept, so tools/nightly-preflight.py --artifacts finds a pin's RPM under
the main commit that set it. ARTIFACTS/<sha>/ci.json records every check.
"""
import argparse
import datetime
import fnmatch
import json
import os
import time
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(os.environ.get('LUMA_INTERIM_REPO', '/srv/dev-storage/git/luma.git'))
ARTIFACTS = Path(os.environ.get('LUMA_INTERIM_ARTIFACTS', '/srv/dev-storage/projects/luma-interim/artifacts'))
WORK = Path(os.environ.get('LUMA_INTERIM_WORK', '/srv/ssd-build/interim-ci'))
GH_CACHE = Path(os.environ.get('LUMA_INTERIM_GH_CACHE', '/srv/dev-storage/projects/luma-interim/cache/gh'))
# Shared dnf5 cache seed. Jobs never mount it: each gets a private reflinked copy (seed_dnf_cache), and a
# passed job publishes its copy back (publish_dnf_cache). Mounting one cache into concurrent jobs let one
# job's transaction delete packages another job was still verifying (keepcache=0).
DNF_CACHE = WORK / 'dnf-seed'
DNF_KEEP_DAYS = 30
DNF_PACKAGES_CAP = 10 << 30
HERE = Path(__file__).resolve().parent
CHECK_IMAGE = 'localhost/luma-interim-ci:3'
NCPUS = os.environ.get('LUMA_INTERIM_NCPUS', '8')
TOOLS = 'git podman cpio curl patch rpm-build rpmdevtools dnf5-plugins python3 findutils glibc-langpack-en'


def sh(*args, **kw):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kw).stdout


# scripts/os/release-at-merge.py INTERIM_BOT: the forge's release commits.
RELEASER = ('Luma interim release', 'interim-release@luma-build.invalid')


def check_view(src, commit, base):
    """The commit Source checks run on. An interim release commit sits on its
    merge commit, so checks reading HEAD^1 would see only the release; they get
    the release's tree as one commit on main instead (its Release-through still
    names the merge), as GitHub checks a pull request's test merge."""
    parents = sh('git', '-C', str(src), 'rev-parse', f'{commit}^@').split()
    body = sh('git', '-C', str(src), 'log', '-1', '--format=%B', commit)
    through = re.search(r'^Release-through: ([0-9a-f]{40})$', body, re.M)
    author = sh('git', '-C', str(src), 'log', '-1', '--format=%ae', commit).strip()
    if author != RELEASER[1] or not through or parents == [base]:
        return commit
    env = dict(os.environ, GIT_AUTHOR_NAME=RELEASER[0], GIT_AUTHOR_EMAIL=RELEASER[1],
               GIT_COMMITTER_NAME=RELEASER[0], GIT_COMMITTER_EMAIL=RELEASER[1])
    view = sh('git', '-C', str(src), 'commit-tree', f'{commit}^{{tree}}', '-p', base, '-m',
              f'Source checks of {commit}', '-m', f'Release-through: {through.group(1)}', env=env).strip()
    sh('git', '-C', str(src), 'update-ref', 'refs/interim/check-view', view)  # job clones take refs
    return view


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def glob_re(pattern):
    """GitHub `paths` globs: * stays inside one directory, ** crosses them."""
    out, i = '', 0
    while i < len(pattern):
        if pattern.startswith('**', i):
            out += '.*'
            i += 2
        elif pattern[i] == '*':
            out += '[^/]*'
            i += 1
        elif pattern[i] == '?':
            out += '[^/]'
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(out + r'\Z')


def triggered(workflow, changed):
    paths = (workflow.get(True) or workflow.get('on') or {}).get('pull_request', {}).get('paths')
    if paths is None:
        return True
    regexes = [glob_re(p) for p in paths]
    return any(r.match(path) for r in regexes for path in changed)


# Job definitions: ci/workflows (GitHub Actions does not run them); .github/workflows before the move.
WORKFLOW_DIRS = ('ci/workflows', '.github/workflows')
ACTION_DIRS = ('ci/actions/', '.github/actions/')


def workflow_dir(src):
    return next((d for d in WORKFLOW_DIRS if (src / d).is_dir()), WORKFLOW_DIRS[-1])


def load(src, name):
    import yaml  # luma-build has PyYAML; exec-job (ARM VM) does not need it
    return yaml.safe_load((src / workflow_dir(src) / name).read_text())


def inputs_env(src):
    return dict(line.split('=', 1) for line in (src / 'config/desktop/inputs.env').read_text().splitlines()
                if line and not line.startswith('#') and '=' in line)


def subst(text, values):
    return re.sub(r'\$\{\{\s*([\w.]+)\s*\}\}', lambda m: str(values.get(m.group(1), m.group(0))), text)


def upload_paths(step, values):
    lines = [subst(line.strip(), values) for line in step['with']['path'].splitlines() if line.strip()]
    return subst(step['with']['name'], values), lines


def source_checks(src):
    """One job per source-checks.yml job: its run steps, minus tool installs."""
    workflow = load(src, 'source-checks.yml')
    jobs = []
    for name, job in workflow['jobs'].items():
        steps = []
        for step in job.get('steps', []):
            run = step.get('run')
            if not run or re.search(r'apt-get|pip" install|/pip install|debconf', run):
                continue
            steps.append({'name': step.get('name', ''), 'run': run})
        if steps:
            jobs.append({'name': f'source-checks/{name}', 'kind': 'check', 'arch': 'x86_64',
                         'image': CHECK_IMAGE, 'steps': steps, 'env': {'RUNNER_TEMP': '/tmp'}})
        else:
            jobs.append({'name': f'source-checks/{name}', 'kind': 'skip', 'arch': 'x86_64',
                         'reason': 'only an external action (no local equivalent)'})
    return jobs


def module(path, name):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses look their module up
    spec.loader.exec_module(mod)
    return mod


def norm(name):
    return re.sub(r'[^A-Z0-9]', '_', name.upper())


def inert(src, base, path):
    """A workflow or action edit that cannot change what interim CI builds: it
    writes its own build steps and runs no `uses:` action, except the run steps
    it reads from desktop-packages.yml, which count when they differ."""
    if path in tuple(f'{d}/desktop-packages.yml' for d in WORKFLOW_DIRS):
        import yaml

        def runs(text):
            workflow = yaml.safe_load(text) if text else {}
            return [step['run'] for job in (workflow or {}).get('jobs', {}).values() for step in job.get('steps', []) if 'run' in step]
        if not (src / path).exists():
            return True  # moved: the file at its new place is compared instead
        old = ''
        for d in WORKFLOW_DIRS:  # the base's copy, wherever the base kept it
            done = subprocess.run(['git', '-C', str(src), 'show', f'{base}:{d}/desktop-packages.yml'], text=True, capture_output=True)
            if done.returncode == 0:
                old = done.stdout
                break
        return runs(old) == runs((src / path).read_text())
    return path.startswith(tuple(f'{d}/' for d in WORKFLOW_DIRS) + ACTION_DIRS)


def cohort_record_arches(src, base, changed):
    """The CPUs a change can affect when all it does is set per-CPU records of the same interim
    toolkit cohort (the aarch64 pin added once ci-arm.sh built that CPU); None for any other change."""
    path = 'config/os/desktop-toolkit-cohort.json'
    if changed != [path]:
        return None
    done = subprocess.run(['git', '-C', str(src), 'show', f'{base}:{path}'], text=True, capture_output=True)
    if done.returncode != 0:
        return None
    old, new = json.loads(done.stdout), json.loads((src / path).read_text())
    old_pin, new_pin = old.pop('interim', None) or {}, new.pop('interim', None) or {}
    if old != new or not old_pin or old_pin.get('commit') != new_pin.get('commit'):
        return None
    before, after = old_pin.get('records', {}), new_pin.get('records', {})
    return {arch for arch in before.keys() | after.keys() if before.get(arch) != after.get(arch)}


def owed_base_jobs(base_record, arches):
    """The jobs of these CPUs that the base commit's CI still owes (not passed). Before its cohort
    record for a CPU is pinned, the base's builds of that CPU cannot pass admission, so ci-arm.sh
    skips them there in favour of the commit that pins the record; that commit runs them."""
    return [dict({k: v for k, v in job.items() if k != 'result'}, carried_from=base_record['commit'])
            for job in base_record.get('jobs', [])
            if job['arch'] in arches and job['kind'] not in ('skip', 'fail')
            and job.get('result', {}).get('status') != 'pass']


def package_jobs(src, base, changed, full=False):
    """The package jobs GitHub would run. By default narrowed for the interim: a change to
    config/desktop/inputs.env makes GitHub rebuild every component on both CPUs; here only
    the packages whose own paths changed, or whose inputs.env keys changed, are built.
    The pin coverage in ci.json then shows every newly pinned NEVRA has a build. --full
    restores GitHub's selection."""
    values = inputs_env(src)
    old = dict(line.split('=', 1) for line in sh('git', '-C', str(src), 'show', f'{base}:config/desktop/inputs.env').splitlines()
               if line and not line.startswith('#') and '=' in line)
    keys = {key for key in old.keys() | values.keys() if old.get(key) != values.get(key)}
    narrow = list(changed) if full else [p for p in changed if p != 'config/desktop/inputs.env' and not inert(src, base, p)]

    def hit(name):
        n = norm(name)
        return not full and any(key.startswith((n + '_', 'LUMA_' + n + '_')) for key in keys)
    images = {'x86_64': values['FEDORA_RPM_BUILD_CONTAINER'], 'aarch64': values['FEDORA_RPM_BUILD_CONTAINER_AARCH64']}
    jobs = []
    admit = 'python3 scripts/os/admit-desktop-toolkit.py --architecture "$LUMA_TARGET_ARCHITECTURE"'
    # GitHub rebuilds the toolkit cohort for these paths (inputs.env among them). Interim CI
    # cannot build a cohort that a GitHub run must admit, so it proves the pinned cohort still
    # admits instead: the admission fails closed when a toolkit input really changed.
    interim = json.loads((src / 'config/os/desktop-toolkit-cohort.json').read_text()).get('interim') \
        if (src / 'config/os/desktop-toolkit-cohort.json').exists() else None
    if triggered(load(src, 'desktop-toolkit.yml'), changed):
        for arch in ('x86_64', 'aarch64'):
            # A CPU whose interim cohort is still owed (pinned --partial): pending with the ARM jobs.
            owed = bool(interim) and arch not in interim['records']
            jobs.append({'name': f'desktop-toolkit/admission/{arch}', 'kind': 'check', 'arch': arch if owed else 'x86_64',
                         'image': CHECK_IMAGE, 'env': {'LUMA_TARGET_ARCHITECTURE': arch},
                         'steps': [{'name': f'Pinned toolkit cohort still admits ({arch}); a changed toolkit '
                                    'input needs a new cohort (a GitHub run, or ci.py toolkit and its pin)',
                                    'run': admit + ' --output /tmp/toolkit'}]})
    revision = 'mkdir -p build && git -c safe.directory="$PWD" rev-parse HEAD > build/SOURCE-REVISION'

    # Desktop packages: fixed jobs, recipes and uploads read from the workflow.
    workflow = load(src, 'desktop-packages.yml')
    recipes = set(re.findall(r'scripts/packages/build-([\w.-]+)\.sh', (src / workflow_dir(src) / 'desktop-packages.yml').read_text()))
    shared = full or any(p in ('scripts/packages/run-in-rpm-builder.sh', *(f'{d}/desktop-packages.yml' for d in WORKFLOW_DIRS),
                               'scripts/packages/spec-release.sh') for p in narrow)
    if triggered(workflow, narrow) or any(hit(r) for r in recipes):
        for name, job in workflow['jobs'].items():
            include = job.get('strategy', {}).get('matrix', {}).get('include')
            archs = [row['architecture'] for row in include] if include else [job['env']['LUMA_TARGET_ARCHITECTURE']]
            for arch in archs:
                ctx = {'matrix.architecture': arch}
                steps, artifact = [], None
                for step in job['steps']:
                    run = step.get('run', '')
                    recipe = re.search(r'bash scripts/packages/build-([\w.-]+)\.sh', run)
                    if recipe and (shared or hit(recipe.group(1)) or any(f'/{recipe.group(1)}' in '/' + p for p in narrow)):
                        steps.append({'name': step.get('name', ''), 'run': subst(run, ctx)})
                    elif 'rpm --eval' in run:
                        steps.append({'name': step.get('name', ''), 'run': subst(run, ctx)})
                    if step.get('uses', '').startswith('actions/upload-artifact'):
                        artifact = upload_paths(step, ctx)
                if not any('scripts/packages/build-' in step['run'] for step in steps):
                    continue
                env = {k: subst(str(v), ctx) for k, v in job.get('env', {}).items()}
                env['RPM_BUILD_NCPUS'] = NCPUS
                jobs.append({'name': f'desktop-packages/{name}/{arch}', 'kind': 'build', 'arch': arch,
                             'image': images[arch], 'env': env, 'steps': steps,
                             'artifact': artifact[0], 'paths': artifact[1]})

    # Native desktop components: desktop-package-matrix.py selects the rows.
    dpm = module(src / 'scripts/os/desktop-package-matrix.py', 'desktop_package_matrix')
    registry = json.loads((src / dpm.REGISTRY).read_text())['groups']
    if triggered(load(src, 'desktop-components.yml'), narrow) or any(hit(g) for g in registry):
        if full:
            matrix = json.loads(sh(sys.executable, '-B', 'scripts/os/desktop-package-matrix.py', '--base', base, cwd=src))
        else:
            def prior(path):
                done = subprocess.run(['git', '-C', str(src), 'show', f'{base}:{path}'], text=True, capture_output=True)
                return done.stdout if done.returncode == 0 else None
            prev_registry = json.loads(prior(dpm.REGISTRY) or 'null') if dpm.REGISTRY in narrow else None
            prev_workflow = prior(dpm.WORKFLOW) if dpm.WORKFLOW in narrow else None
            matrix = dpm.matrix(src, set(narrow), prev_registry, prev_workflow, None)
            listed = {(row['component'], row['architecture']) for row in matrix['include']}
            matrix['include'] += [row for row in dpm.matrix(src, None)['include']
                                  if hit(row['component']) and (row['component'], row['architecture']) not in listed]
        for row in matrix['include']:
            arch, steps = row['architecture'], []
            if row['toolkit']:
                steps.append({'name': 'Admit already checked matching toolkit', 'run': admit})
            steps.append({'name': 'Build and check the selected component', 'run':
                          f'test "$(rpm --eval \'%{{_arch}}\')" = "$LUMA_TARGET_ARCHITECTURE"\n{revision}\n'
                          'export SOURCE_DATE_EPOCH=$(git -c safe.directory="$PWD" log -1 --format=%ct HEAD)\n'
                          f'bash {shlex.quote(row["recipe"])}'})
            if row['spec']:
                spec = shlex.quote(row['spec'])
                steps.append({'name': 'Verify the noarch package identity and shipped payload', 'run':
                              f'python3 scripts/os/check-native-noarch-package.py --spec {spec}\n'
                              f'd=build/packages/$(rpmspec --query --rpms --qf "%{{NAME}}" {spec})\n'
                              'ln -sfn "${d#build/}" build/.noarch-package'})
                paths = ['build/.noarch-package/RPMS/', 'build/.noarch-package/SRPMS/',
                         'build/.noarch-package/SHA256SUMS', 'build/SOURCE-REVISION']
            else:
                paths = ['build/packages/**/RPMS/', 'build/packages/**/SRPMS/', 'build/packages/**/SHA256SUMS',
                         'build/SOURCE-REVISION']
            jobs.append({'name': f'desktop-components/{row["component"]}/{arch}', 'kind': 'build', 'arch': arch,
                         'image': images[arch], 'toolkit': row['toolkit'], 'steps': steps,
                         'env': {'LUMA_TARGET_ARCHITECTURE': arch, 'LUMA_RPM_BUILDER_DIRECT': '1',
                                 'LUMA_RPM_BUILDER_ARCHITECTURE': arch, 'RPM_BUILD_NCPUS': NCPUS},
                         'artifact': f'desktop-{row["component"]}-{arch}', 'paths': paths})

    # Native desktop UI: desktop-ui-matrix.py selects the components, on both CPUs.
    ui = module(src / 'scripts/os/desktop-ui-matrix.py', 'desktop_ui_matrix')
    if triggered(load(src, 'desktop-ui.yml'), narrow) or any(hit(c) for c in ui.COMPONENTS):
        sh(sys.executable, '-B', 'tests/os/test_desktop_ui_matrix.py', cwd=src)
        if full:
            components = json.loads(sh(sys.executable, '-B', 'scripts/os/desktop-ui-matrix.py', '--base', base, cwd=src))
        else:
            components = [c for c in ui.COMPONENTS if c in ui.select(narrow) or hit(c)]
        for component in components:
            for arch in ('x86_64', 'aarch64'):
                jobs.append({'name': f'desktop-ui/{component}/{arch}', 'kind': 'build', 'arch': arch,
                             'image': images[arch], 'toolkit': True,
                             'env': {'LUMA_TARGET_ARCHITECTURE': arch, 'LUMA_RPM_BUILDER_DIRECT': '1',
                                     'LUMA_DESKTOP_UI_COMPONENT': component, 'RPM_BUILD_NCPUS': NCPUS},
                             'steps': [{'name': 'Admit already checked matching toolkit', 'run': admit},
                                       {'name': 'Build and check UI component',
                                        'run': f'{revision}\nbash scripts/os/build-desktop-ui.sh'}],
                             'artifact': f'desktop-ui-{component}-{arch}',
                             'paths': [f'build/packages/{component}/RPMS/', f'build/packages/{component}/SRPMS/',
                                       f'build/packages/{component}/SHA256SUMS', 'build/SOURCE-REVISION']})
    return jobs


# Packages package-check never builds. Every entry is a package this runner cannot build from a
# checkout at all; any other touched package without a build fails its job.
PACKAGE_CHECK_SKIP = {
    # Kernels build for hours from device trees the kernel pipeline holds (scripts/kernel, scripts/devices).
    'kernel-luma-rpi': 'a kernel, built natively on aarch64 from the recorded Raspberry Pi tree by the kernel pipeline',
    'kernel-modules-luma-fp6': 'kernel modules built against the FP6 device kernel tree by the device pipeline',
    'kernel-surface-pro12': 'a kernel, packaged from the device kernel tree by scripts/devices/build-sp12in-kernel-package.sh',
    # Inputs that exist only on the hosts that assemble them, not in a checkout.
    'luma-android-images': 'Android system images assembled from LUMA_ANDROID_TERMINAL_PAIR_DIR/LUMA_ANDROID_IMAGE_MEMBERS',
    'luma-fp6-firmware': 'packs the Fairphone 6 vendor firmware tars (build-luma-fp6-firmware.sh FIRMWARE_TAR EXTRA_TAR), not in the repository',
    'viola-browser-stable': 'needs the admitted multi-GB Chromium engine archive (LUMA_VIOLA_ENGINE_ARCHIVE), built out of band',
}
# Recipes the generic scan cannot read: they take positional arguments, or write their RPMs outside
# build/packages. Each entry is how package-check calls one for a package: the recipe, its arguments,
# the source paths that count as the package's, and where its RPMs land. In arguments and outputs
# {checkout} is the merge checkout, {work} a fresh directory the recipe creates (build/package-check-work),
# {platform}/{platform_devel} the pinned luma-developer-platform runtime and its -devel sibling.
CREATOR_APPS = {'grid': 'luma-grid-preview', 'stage': 'luma-stage-preview', 'session': 'luma-session',
                'canvas': 'luma-canvas-preview', 'write': 'luma-write', 'charlie': 'luma-charlie'}
RECIPE_CALLS = {
    # build-creator-external.sh APP SOURCE_ROOT WORK PLATFORM_RPM PLATFORM_DEVEL_RPM: the source-pinned
    # creator apps (src/external/<app>, packaging/rpm/<package>.spec); RPMs in WORK/RPMS.
    **{package: {'recipe': 'scripts/packages/build-creator-external.sh',
                 'args': [app, '{checkout}', '{work}', '{platform}', '{platform_devel}'],
                 'paths': [f'src/external/{app}/'] + (['src/luma-shell-state/org.project_luma.shell-state.gschema.xml']
                                                      if app == 'charlie' else []),
                 'output': '{work}'} for app, package in CREATOR_APPS.items()},
    # build-fp6-gnss-rpm.sh libqmi|modemmanager OUTPUT_DIR (native aarch64): RPMs in OUTPUT_DIR/rpmbuild.
    'libqmi': {'recipe': 'scripts/mobile/build-fp6-gnss-rpm.sh', 'args': ['libqmi', '{work}'], 'paths': [],
               'output': '{work}/rpmbuild'},
    'ModemManager': {'recipe': 'scripts/mobile/build-fp6-gnss-rpm.sh', 'args': ['modemmanager', '{work}'], 'paths': [],
                     'output': '{work}/rpmbuild'},
    # build-fp6-esim-rpm.sh / build-rmtfs-fp6.sh [OUTPUT_DIR] (native aarch64): default output is under
    # build/mobile; RPMs in OUTPUT_DIR/rpmbuild.
    'lpac-fp6': {'recipe': 'scripts/mobile/build-fp6-esim-rpm.sh', 'args': ['{work}'], 'paths': [], 'output': '{work}/rpmbuild'},
    # The recipe checks for its spec's BuildRequires (gcc, make, qrtr-devel...) instead of installing them, and the
    # job's image carries only the CI tools: 'builddep' names the spec the job installs them from before the recipe.
    'rmtfs': {'recipe': 'scripts/mobile/build-rmtfs-fp6.sh', 'args': ['{work}'], 'paths': [], 'output': '{work}/rpmbuild',
              'builddep': 'packaging/rpm/rmtfs-fp6.spec'},
    # build-luma-mod-recovery-drill.sh writes a test package to build/tests/luma-mod-recovery-drill.
    'luma-mod-recovery-drill': {'recipe': 'scripts/packages/build-luma-mod-recovery-drill.sh', 'args': [], 'paths': [],
                                'output': 'build/tests/luma-mod-recovery-drill'},
}
PACKAGE_CHECK_WORK = 'build/package-check-work'
# Beside the job's checkout: the pinned builds its BuildRequires step offers dnf (stage_requires).
BUILDREQUIRES = 'buildrequires'
# Builder plumbing every recipe runs: a change to it selects the workflow packages (package_jobs), not every package.
BUILD_HELPERS = {'scripts/packages/run-in-rpm-builder.sh', 'scripts/packages/spec-release.sh',
                 'scripts/packages/patch-series.sh', 'scripts/packages/fetch-source-rpm.sh'}
# Luma RPMs recipes take by environment variable: the build/packages directory and the RPM name.
DEP_ENV = {'LUMA_PLATFORM_RPM': ('luma-developer-platform', 'luma-developer-platform'),
           'LUMA_LEAF_RPM': ('luma-leaf', 'luma-leaf'), 'LUMA_BACKGROUND_RPM': ('luma-background', 'luma-background'),
           'LUMA_CONTINUITY_PRAIRIE_RPM': ('prairie-core-apps', 'prairie-core-apps')}
# Where pinned RPMs live: the nightly pool (colon-separated list), then the interim CI artifacts.
# The nightly's RPM pool. /srv/luma-build/pool-current is repointed by
# /srv/dev-storage/projects/luma-os/build/repoint-pool-current.sh after every successful publish.
# Its age is the pool's content: the newest RPM in it, never the link. A missing link, an empty
# pool or one whose newest RPM is older than 3 days fails the job (pool_problem).
POOL_LINK = Path('/srv/luma-build/pool-current')
POOL_MAX_AGE = 3 * 86400
POOL = [Path(p) for p in os.environ.get('LUMA_INTERIM_POOL', str(POOL_LINK)).split(':') if p]


def pool_problem():
    """Why the default pool can't be trusted, or None. An explicit LUMA_INTERIM_POOL is taken as given."""
    if os.environ.get('LUMA_INTERIM_POOL'):
        return None
    fix = 'run repoint-pool-current.sh PIPELINE_ROOT after a successful nightly publish'
    if not POOL_LINK.is_symlink() or not POOL_LINK.resolve().is_dir():
        return f'{POOL_LINK} is missing or broken; {fix}'
    pool = POOL_LINK.resolve()
    newest = max((entry.stat().st_mtime for entry in os.scandir(pool) if entry.name.endswith('.rpm')), default=None)
    if newest is None:
        return f'{POOL_LINK} -> {pool} holds no RPMs; {fix}'
    age = time.time() - newest
    if age > POOL_MAX_AGE:
        stamp = time.strftime('%Y-%m-%d', time.gmtime(newest))
        return (f'{POOL_LINK} -> {pool}: its newest RPM is from {stamp} ({age / 86400:.1f} days, limit 3); '
                f'the nightly has not added builds since, or the link points at an old pool; {fix}')
    return None
RECIPE = re.compile(r'(?:^|/)scripts/(?:[^/]+/)*build-[^/]+\.sh\Z')
CASE_ARM = re.compile(r'^[ \t]*([\w.+|-]+)\)[ \t]*\n(.*?)^[ \t]*;;[ \t]*$', re.M | re.S)
# Directories every package's recipe names; naming one does not make a package of all of it.
SHARED_DIRS = {'src', 'src/external', 'tests', 'tests/unit', 'tests/fixtures', 'patches', 'packaging', 'packaging/rpm', 'config',
               'config/desktop', 'data', 'scripts', 'scripts/packages', 'scripts/os', 'scripts/os/lib', 'tools'}
ARCH_VAR = re.compile(r'\$\{?(?:architecture|arch|platform_arch|LUMA_TARGET_ARCHITECTURE)\}?|\$\(uname -m\)')


def code_lines(text):
    """A recipe's executable lines: no comments, no messages."""
    return '\n'.join(line for line in text.splitlines()
                     if not line.lstrip().startswith('#') and not re.search(r'\b(?:printf|echo)\b', line))


def spec_buildrequires(spec):
    """{name: requirement} for each BuildRequires a spec states literally (no macros, rich deps or paths)."""
    found = {}
    for value in re.findall(r'^BuildRequires:[ \t]*(.+)$', spec.split('\n%changelog', 1)[0], re.M):
        tokens = [] if '(' in value or '%' in value else value.replace(',', ' ').split()
        while tokens:
            name = tokens.pop(0)
            requirement = name
            if tokens[:1] and tokens[0] in ('=', '<', '>', '<=', '>=') and len(tokens) > 1:
                requirement = f'{name} {tokens.pop(0)} {tokens.pop(0)}'
            if re.fullmatch(r'[A-Za-z0-9][\w.+-]*', name):
                found[name] = requirement
    return found


def buildrequires_step(requirements):
    """The job step that installs, from the staged pinned builds, the requirements Fedora's repositories cannot satisfy."""
    return '\n'.join([
        f'repo="$PWD/../{BUILDREQUIRES}"; need=()',
        f'for requirement in {" ".join(shlex.quote(r) for r in requirements)}; do',
        '  if [ -n "$(dnf5 -q repoquery --available --whatprovides "$requirement" 2>/dev/null)" ]; then',
        '    echo "from Fedora: $requirement"; else need+=("$requirement"); fi',
        'done',
        '[ ${#need[@]} = 0 ] && exit 0',
        'dnf5 -y -q install createrepo_c >/dev/null',
        'createrepo_c -q "$repo"',
        'dnf5 -y --setopt=install_weak_deps=False --repofrompath="luma-pins,$repo" --setopt=luma-pins.gpgcheck=0 '
        'install "${need[@]}"'])


def pinned_nevras(read, pr):
    """Every binary NEVRA the pin files name; read(path) returns a pin file's text."""
    pins = []
    for path in pr.PIN_FILES:
        for token in re.split(r'[\s=]+', read(path) or ''):
            match = pr.NEVRA.match(token)
            if match and match.group('arch') != 'src' and token not in pins:
                pins.append(token)
    return pins


def package_check_jobs(src, base, head, changed, covered):
    """package-check/<package>/<arch>: every package the change base..head touches that the jobs
    in `covered` (package_jobs) do not build. The package's recipe runs in the pinned Fedora
    builder on a fresh checkout, so its %check runs; its Luma build dependencies come from the
    pinned builds (pool or interim artifacts), staged where the recipe reads them. A touched
    package with no recipe, or a dependency with no pin, fails at once. Paths a package counts:
    its release paths (package_releases.py, tests included), its recipe and the scripts that
    recipe runs, the repository paths those name (for a recipe shared by several packages, its
    own case arm), and src/<package>/."""
    pr = module(src / 'scripts/os/lib/package_releases.py', 'package_releases_check')
    tree, old = pr.Tree(src, head), pr.Tree(src, base)
    found = pr.packages(tree)
    values = inputs_env(src)
    images = {'x86_64': values['FEDORA_RPM_BUILD_CONTAINER'], 'aarch64': values['FEDORA_RPM_BUILD_CONTAINER_AARCH64']}
    groups = json.loads(tree.read('config/os/desktop-build-groups.json') or '{"groups": {}}')['groups']
    every = tree.files('')
    scripts = {p: tree.read(p) or '' for p in every if RECIPE.search(p)}
    dirs = {p.split('/', 2)[1] for p in every if p.startswith('src/') and p.count('/') >= 2}
    owned = {p for package in found.values() for p in package.paths if p.endswith('/')}
    pins = pinned_nevras(tree.read, pr)
    pin_names = {pr.NEVRA.match(n).group('name') for n in pins}

    # What package_jobs already builds: the recipes its jobs run, the UI components, the toolkit.
    runs = '\n'.join(step['run'] for job in covered for step in job.get('steps', []))
    built = set(re.findall(r'scripts/(?:[\w-]+/)*build-[\w.-]+\.sh', runs))
    built_names = {job['env']['LUMA_DESKTOP_UI_COMPONENT'] for job in covered
                   if 'LUMA_DESKTOP_UI_COMPONENT' in job.get('env', {})}
    if any(job['name'].startswith('desktop-toolkit/') for job in covered):
        built_names |= {'gtk4', 'libadwaita', 'luma-developer-platform', 'google-figtree-fonts'}

    def recipe_of(name, package):
        if name in RECIPE_CALLS:
            recipe = RECIPE_CALLS[name]['recipe']
            return (recipe, None) if recipe in scripts else (None, f'its RECIPE_CALLS recipe {recipe} is missing')
        if package.group and groups.get(package.group, {}).get('recipe') in scripts:
            return groups[package.group]['recipe'], None
        if f'scripts/packages/build-{name}.sh' in scripts:
            return f'scripts/packages/build-{name}.sh', None
        own = [p for p in package.paths if p in scripts]
        if len(own) == 1:
            return own[0], None
        named = sorted(p for p, body in scripts.items() if package.release_file in code_lines(body) or
                       (package.series and f'patches/{name}/' in code_lines(body)))
        if len(named) > 1:
            named = [p for p in named if p.startswith('scripts/packages/')] or named
        if len(named) == 1:
            return named[0], None
        if named:
            return None, f'several recipes name {package.release_file}: {", ".join(named)}'
        return None, f'no recipe builds it: no scripts/packages/build-{name}.sh, and no build script names {package.release_file}'

    def closure(recipe):
        """The recipe and the build scripts it runs; another package's recipe (a dependency
        built when its RPM is missing) is not part of it."""
        seen, todo = [], [recipe]
        while todo:
            path = todo.pop()
            if path in seen:
                continue
            seen.append(path)
            for ref in re.findall(r'((?:scripts/[\w./-]*/)?build-[\w.-]+\.sh)', code_lines(scripts.get(path, ''))):
                target = ref if '/' in ref else str(Path(path).parent / ref)
                if target in scripts and target not in seen and target not in {r for r, _ in recipes.values()}:
                    todo.append(target)
        return seen

    def for_package(text, name):
        """A shared recipe's text without the case arms of the other packages it builds."""
        return CASE_ARM.sub(lambda m: m.group(0) if name in m.group(1).split('|') or
                            not set(m.group(1).split('|')) <= set(found) else '', text)

    def matches(path, own):
        return any(path == s or (s.endswith('/') and path.startswith(s)) or path.startswith(s + '/') or
                   ('*' in s and fnmatch.fnmatchcase(path, s)) for s in own)

    recipes = {name: recipe_of(name, package) for name, package in found.items()}
    jobs, deps_of = [], {}
    for name, package in sorted(found.items()):
        recipe, problem = recipes[name]
        call = RECIPE_CALLS.get(name)
        texts = {}
        own = set(package.paths) | set(call['paths'] if call else [])
        if recipe:
            for path in closure(recipe):
                texts[path] = code_lines(scripts[path] if path == recipe else for_package(scripts[path], name))
                own.add(path)
            for text in texts.values():
                # Repository paths: $repo_root/<path>, or <path> as a word (recipes run in the checkout).
                for ref in re.findall(r'(?:\$\{?repo_root\}?/|(?<=[\s"\'=(])|^)((?:src|tests|patches|packaging|config|data|scripts|tools)/'
                                      r'[A-Za-z0-9._+*-][A-Za-z0-9._+*/-]*)(?![A-Za-z0-9._+*/$-])', text, re.M):
                    if ref.rstrip('/.') not in SHARED_DIRS:
                        own.add(ref.rstrip('.'))
        if name in dirs and f'src/{name}/' not in owned:
            own.add(f'src/{name}/')
        own -= set(pr.PIN_FILES) | BUILD_HELPERS | {d + '/' for d in SHARED_DIRS}
        hits = [p for p in changed if not p.endswith('.md') and p not in pr.PIN_FILES and matches(p, own)]
        # A release commit's own Release line is not a change to test.
        if package.release_file in hits and pr.normal(old.read(package.release_file), package.series) == \
                pr.normal(tree.read(package.release_file), package.series):
            hits.remove(package.release_file)
        if not hits or name in built_names or (recipe and recipe in built):
            continue
        spec = tree.read(package.release_file) or ''
        exclusive = re.search(r'^ExclusiveArch:\s*(.+)$', spec, re.M)
        arm_only = bool(exclusive and 'aarch64' in exclusive.group(1) and 'x86_64' not in exclusive.group(1)
                        and '%' not in exclusive.group(1)) or bool(recipe and re.search(
                            r'\[\s*"\$\((?:uname -m)\)"\s*=\s*aarch64\s*\]|\[\s*"\$architecture"\s*=\s*aarch64\s*\]\s*&&',
                            texts[recipe]))
        arch = 'aarch64' if arm_only else 'x86_64'
        job = {'name': f'package-check/{name}/{arch}', 'package': name, 'arch': arch, 'touched': hits[:5]}
        if name in PACKAGE_CHECK_SKIP:
            jobs.append(dict(job, kind='skip', reason=PACKAGE_CHECK_SKIP[name]))
            continue
        if problem:
            jobs.append(dict(job, kind='fail', reason=f'{name} is touched ({hits[0]}) but {problem}; add a recipe, '
                             'or list it in PACKAGE_CHECK_SKIP (tools/interim/ci.py) with the reason it cannot build here'))
            continue

        # Luma build dependencies the recipe reads: build/packages/<dir>, "<dir>/RPMS/" strings,
        # "<dir>:<rpm>" pairs and the DEP_ENV variables. Each is staged from its pinned NEVRAs.
        text = ARCH_VAR.sub(arch, '\n'.join(texts.values()))
        outputs = {name, Path(recipe).stem[len('build-'):]} | set(re.findall(
            r'\b\w*out\w*=["\']?\$\{?repo_root\}?/build/packages/([A-Za-z0-9][\w+-]*(?:\.[A-Za-z][\w+-]*)*)', text))
        wanted = {}  # dir -> {'rpms': names or None, 'dests': set}
        for d, rest in re.findall(r'build/packages/([A-Za-z0-9][\w.+-]*)(/[^\s"\';)]*)?', text):
            if d in outputs or re.search(r'\.(?:work|lock)\b|\.$', d):  # recipes' scratch, not packages
                continue
            entry = wanted.setdefault(d, {'rpms': None, 'dests': set()})
            # The file the recipe reads, by an inputs.env NEVRA key ($FIGTREE_NEVRA.rpm), names the RPM.
            for key in re.findall(r'\$\{?([A-Z][A-Z0-9_]*)\}?\.rpm', rest or ''):
                if pr.NEVRA.match(values.get(key, '')):
                    entry['rpms'] = (entry['rpms'] or set()) | {pr.NEVRA.match(values[key]).group('name')}
            segments = []
            for segment in (rest or '').strip('/').split('/'):
                if not segment or '$' in segment or '*' in segment or segment.endswith('.rpm'):
                    break
                segments.append(segment)
            if segments:
                entry['dests'].add('/'.join(['build/packages', d] + segments))
        for d, rest in re.findall(r'["\s]([a-z][\w.+-]*)/RPMS/([^\s"\']*)', text):
            if d not in outputs:
                entry = wanted.setdefault(d, {'rpms': None, 'dests': set()})
                for key in re.findall(r'\$\{?([A-Z][A-Z0-9_]*)\}?\.rpm', rest):
                    if pr.NEVRA.match(values.get(key, '')):
                        entry['rpms'] = (entry['rpms'] or set()) | {pr.NEVRA.match(values[key]).group('name')}
        for d, rpm in re.findall(r'\b([a-z][\w.+-]*):([a-z][\w.+-]*)\b', text):
            if rpm in pin_names and d not in outputs:
                wanted.setdefault(d, {'rpms': None, 'dests': set()})['rpms'] = {rpm}
        env_exports = []
        for var, (d, rpm) in DEP_ENV.items():
            if re.search(r'\$\{?' + var + r'\b', text) and d not in outputs:
                entry = wanted.setdefault(d, {'rpms': None, 'dests': set()})
                env_exports.append((var, d, rpm))
        deps, missing = [], []
        for d, entry in sorted(wanted.items()):
            rpms = entry['rpms']
            if rpms is None:
                if d in found:
                    rpms = found[d].binaries
                elif f'scripts/packages/build-{d}.sh' in scripts:  # the specs its recipe builds
                    rpms = set()
                    for spec_path in re.findall(r'packaging/rpm/[A-Za-z0-9._+-]+\.spec', scripts[f'scripts/packages/build-{d}.sh']):
                        spec_name = re.search(r'^Name:\s*(\S+)', tree.read(spec_path) or '', re.M)
                        if spec_name and '%' not in spec_name.group(1):
                            rpms |= pr._spec_binaries(tree.read(spec_path), spec_name.group(1))
                rpms = rpms or {d}
            nevras = [n for n in pins if pr.NEVRA.match(n).group('name') in rpms and
                      pr.NEVRA.match(n).group('arch') in (arch, 'noarch')]
            if not nevras:
                missing.append(f'{d} ({"/".join(sorted(rpms))})')
                continue
            deps.append({'dir': d, 'nevras': nevras, 'dests': sorted(entry['dests'])})
        # BuildRequires of a Luma spec on a package this repository builds, which its recipe does not
        # stage (recipes install Fedora packages in the builder): the pinned build of each, and the
        # pinned builds it requires (stage_requires), are offered to the builder as a local repository.
        # The job installs only those Fedora's repositories cannot provide, so a Luma rebuild of a
        # Fedora package does not replace the one the recipe builds against today.
        if not package.series:
            first_party = {rpm: owner for owner, other in found.items() if not other.series for rpm in other.binaries}
            staged = {pr.NEVRA.match(n).group('name') for dep in deps for n in dep['nevras']}
            for rpm, requirement in sorted(spec_buildrequires(spec).items()):
                nevras = [n for n in pins if pr.NEVRA.match(n).group('name') == rpm and
                          pr.NEVRA.match(n).group('arch') in (arch, 'noarch')]
                if rpm in first_party and nevras and rpm not in staged | package.binaries:
                    deps.append({'dir': first_party[rpm], 'nevras': nevras, 'dests': [], 'install': requirement})
        # A -devel package is never pinned by itself: when the recipe reads <name>-devel, the sibling
        # of the pinned <name> from the same build is staged beside it (luma-developer-platform-devel).
        for dep in (dep for dep in deps if 'install' not in dep):
            for nevra in list(dep['nevras']):
                rpm = pr.NEVRA.match(nevra).group('name')
                devel = nevra.replace(f'{rpm}-', f'{rpm}-devel-', 1)
                if not rpm.endswith('-devel') and devel not in dep['nevras'] and \
                        re.search(re.escape(f'{rpm}-devel') + r'(?![\w.+])', text):
                    dep['nevras'].append(devel)
        arguments, output = [], None
        if call:
            output = call['output'].format(work=PACKAGE_CHECK_WORK)
            platform = next((n for n in pins if pr.NEVRA.match(n).group('name') == 'luma-developer-platform'
                             and pr.NEVRA.match(n).group('arch') == arch), None)
            uses_platform = any('{platform' in a for a in call['args'])
            if uses_platform and not platform:
                missing.append('luma-developer-platform (luma-developer-platform)')
            elif uses_platform:
                # -devel is not pinned by itself: it is the pinned runtime's sibling from the same build.
                devel = platform.replace('luma-developer-platform-', 'luma-developer-platform-devel-', 1)
                sdk = [n for n in pins if pr.NEVRA.match(n).group('name') == 'luma-developer-platform-sdk']
                stage_dir = f'build/packages/luma-developer-platform/{arch}/RPMS'
                deps = [dep for dep in deps if dep['dir'] != 'luma-developer-platform']
                deps.append({'dir': 'luma-developer-platform', 'nevras': [platform, devel, *sdk], 'dests': [stage_dir]})
            for argument in call['args']:
                argument = argument.format(checkout='"$PWD"', work=f'"$PWD/{PACKAGE_CHECK_WORK}"',
                                           platform=f'"$PWD/build/packages/luma-developer-platform/{arch}/RPMS/{platform}.rpm"',
                                           platform_devel=f'"$PWD/build/packages/luma-developer-platform/{arch}/RPMS/'
                                           f'{(platform or "").replace("luma-developer-platform-", "luma-developer-platform-devel-", 1)}.rpm"')
                arguments.append(argument if argument.startswith('"') else shlex.quote(argument))
        if missing:
            jobs.append(dict(job, kind='fail', reason=f'{name} builds against {", ".join(missing)}, and no {arch} or noarch '
                             f'build of it is pinned in {", ".join(pr.PIN_FILES)}'))
            continue
        exports = []
        for var, d, rpm in env_exports:
            dep = next(dep for dep in deps if dep['dir'] == d)
            nevra = next((n for n in dep['nevras'] if pr.NEVRA.match(n).group('name') == rpm), None)
            if nevra is None:
                jobs.append(dict(job, kind='fail', reason=f'{name} reads {var}, and no {arch} or noarch {rpm} is pinned'))
                break
            rpm_arch = pr.NEVRA.match(nevra).group('arch')
            exports.append(f'export {var}="$PWD/build/packages/{d}/RPMS/{rpm_arch}/{re.sub(r"-[0-9]+:", "-", nevra, count=1)}.rpm"')
        else:
            deps_of[name] = {dep['dir'] for dep in deps}
            command = ' '.join(['bash', shlex.quote(recipe), *arguments])
            same = next((j for j in jobs if j.get('command') == command and j['arch'] == arch), None)
            if same:  # one recipe that builds several of the touched packages runs once
                same['packages'].append(name)
                continue
            jobs.append(dict(job, kind='build', recipe=recipe, command=command, packages=[name], image=images[arch], deps=deps,
                             env={'LUMA_TARGET_ARCHITECTURE': arch, 'LUMA_RPM_BUILDER_DIRECT': '1',
                                  'LUMA_RPM_BUILDER_ARCHITECTURE': arch, 'RPM_BUILD_NCPUS': NCPUS},
                             steps=[*([{'name': 'Install Luma BuildRequires Fedora does not provide (pinned builds)',
                                         'run': buildrequires_step([dep['install'] for dep in deps if dep.get('install')])}]
                                       if any(dep.get('install') for dep in deps) else []),
                                    {'name': f'Build {name} with its %check ({recipe})', 'run': '\n'.join([
                                 f'test "$(rpm --eval \'%{{_arch}}\')" = "$LUMA_TARGET_ARCHITECTURE"',
                                 'mkdir -p build && git -c safe.directory="$PWD" rev-parse HEAD > build/SOURCE-REVISION',
                                 'export SOURCE_DATE_EPOCH=$(git -c safe.directory="$PWD" log -1 --format=%ct HEAD)',
                                 *exports,
                                 *([f'dnf5 -y -q builddep {shlex.quote(call["builddep"])}'] if call and call.get('builddep') else []),
                                 command])}],
                             artifact=f'package-check-{name}-{arch}',
                             # Every RPM the recipe leaves, wherever under its output it lands.
                             paths=[f'{output or "build/packages"}/**/*.rpm', f'{output or "build/packages"}/**/SHA256SUMS',
                                    'build/SOURCE-REVISION']))
    # A dependency this change also rebuilds runs first, so its job finds the new pin's RPM.
    ordered, placed = [], set()

    def place(job):
        if job['name'] in placed:
            return
        placed.add(job['name'])
        for other in jobs:
            if other.get('package') in deps_of.get(job.get('package'), ()):
                place(other)
        ordered.append(job)
    for job in jobs:
        place(job)
    return ordered


def locate(nevra, commit, origin):
    """The pinned RPM file for nevra: this run's own builds, the nightly pool, then the interim CI
    build of the commit that set the pin (or its toolkit cohort), as nightly-preflight.py finds it."""
    name = re.sub(r'-\d+:', '-', nevra, count=1) + '.rpm'
    for directory in sorted((ARTIFACTS / commit).glob('*/')) if (ARTIFACTS / commit).is_dir() else []:
        hit = next(directory.rglob(name), None)
        if hit:
            return hit
    for pool in POOL:
        if (pool / name).is_file():
            return pool / name
    if not ARTIFACTS.is_dir():
        return None
    preflight = module(HERE.parent / 'nightly-preflight.py', 'nightly_preflight')
    setter = preflight.setter(origin, commit, nevra)
    builds = preflight.interim_chain(origin, setter, commit) if setter else []
    cohort = preflight.interim_cohort(origin, commit)
    for built in builds + ([cohort] if cohort else []):
        if (ARTIFACTS / built).is_dir():
            hit = next((ARTIFACTS / built).rglob(name), None)
            if hit:
                return hit
    return None


def stage_deps(job, commit, origin, src):
    """Copy each pinned dependency into the checkout where the recipe reads it; the reason when one is missing."""
    if job.get('deps') and (problem := pool_problem()):
        return problem
    for dep in job.get('deps', []):
        for nevra in dep['nevras']:
            found = locate(nevra, commit, origin)
            if not found and dep.get('install'):
                continue  # offered only: the builder's Fedora repositories may satisfy it (buildrequires_step)
            if not found:
                return (f'dependency {nevra} ({dep["dir"]}) is pinned, but no build of it is in this run, the pool '
                        f'({":".join(map(str, POOL))}) or the interim CI artifacts of the commit that pinned it')
            header = subprocess.run(['rpm', '-qp', '--nosignature', '--qf', '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}', str(found)],
                                    capture_output=True, text=True).stdout
            if header != re.sub(r'-\d+:', '-', nevra, count=1):
                return f'dependency {found} carries {header or "no RPM header"}, not {nevra}'
            arch = nevra.rsplit('.', 1)[1]
            for dest in [] if dep.get('install') else [f'build/packages/{dep["dir"]}/RPMS/{arch}', *dep['dests']]:
                (src / dest).mkdir(parents=True, exist_ok=True)
                shutil.copy2(found, src / dest / found.name)
            if dep.get('install'):
                (src.parent / BUILDREQUIRES).mkdir(exist_ok=True)
                shutil.copy2(found, src.parent / BUILDREQUIRES / found.name)
    return stage_requires(job, commit, origin, src)


def stage_requires(job, commit, origin, src):
    """Offer beside the staged BuildRequires the pinned build of every package they require by name, and
    so on (Fedora's repositories provide the rest); the reason when a pinned build is not what it claims."""
    staged = src.parent / BUILDREQUIRES
    if not staged.is_dir():
        return None
    pr = module(src / 'scripts/os/lib/package_releases.py', 'package_releases_requires')
    pins = {}
    for nevra in pinned_nevras(lambda path: (src / path).read_text() if (src / path).is_file() else None, pr):
        match = pr.NEVRA.match(nevra)
        if match.group('arch') in (job['arch'], 'noarch'):
            pins.setdefault(match.group('name'), nevra)
    query = lambda path, tag: subprocess.run(['rpm', '-qp', '--nosignature', '--qf', tag, str(path)],
                                             capture_output=True, text=True).stdout
    have = {query(rpm, '%{NAME}') for rpm in staged.glob('*.rpm')}
    todo = sorted(staged.glob('*.rpm'))
    while todo:
        wants = subprocess.run(['rpm', '-qp', '--nosignature', '--requires', str(todo.pop())],
                               capture_output=True, text=True).stdout.split('\n')
        for name in sorted({line.split()[0] for line in wants if line.strip()} - have):
            if name not in pins:
                continue
            nevra = pins[name]
            found = locate(nevra, commit, origin)
            have.add(name)
            if not found:  # not offered: dnf takes it from Fedora, or names what is missing
                continue
            if query(found, '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}') != re.sub(r'-\d+:', '-', nevra, count=1):
                return f'dependency {found} is not {nevra}'
            shutil.copy2(found, staged / found.name)
            todo.append(staged / found.name)
    return None


def toolkit_jobs(src):
    """desktop-toolkit.yml on both CPUs: its incremental dispatch while the GTK, Adwaita and font
    provider pins are the pinned GitHub cohort's; its full cohort build once a release moved one."""
    values = inputs_env(src)
    images = {'x86_64': values['FEDORA_RPM_BUILD_CONTAINER'], 'aarch64': values['FEDORA_RPM_BUILD_CONTAINER_AARCH64']}
    pin = json.loads((src / 'config/os/desktop-toolkit-cohort.json').read_text())
    pr = module(src / 'scripts/os/lib/package_releases.py', 'package_releases_toolkit')
    _, moved = pr.toolkit_differences(src, pin['source'], pin.get('assigned', {}), True)
    if moved:
        step = f'Build the toolkit cohort (provider pins moved: {", ".join(moved)})'
        # The build scripts leave their rpmbuild trees (work.*) under build/packages; the upload
        # globs would keep their RPMs, which no SHA256SUMS covers, and admission refuses those.
        run = '\n'.join([
            'bash scripts/os/build-desktop-toolkit.sh',
            'find build/packages -mindepth 1 -maxdepth 3 -type d -name "work.*" -prune -exec rm -rf {} +'])
    else:
        step = 'Reuse the pinned GitHub providers, build the platform'
        run = '\n'.join([
            'python3 scripts/os/admit-desktop-toolkit.py --architecture "$LUMA_TARGET_ARCHITECTURE" --providers-only',
            'dnf5 -y install build/packages/gtk4/RPMS/"$LUMA_TARGET_ARCHITECTURE"/gtk4-*.rpm build/packages/figtree-fonts/RPMS/noarch/*.rpm',
            'bash scripts/packages/build-luma-developer-platform.sh',
            'git -c safe.directory="$PWD" rev-parse HEAD > build/SOURCE-REVISION'])
    return [{'name': f'desktop-toolkit/build/{arch}', 'kind': 'build', 'arch': arch, 'image': images[arch],
             'toolkit_cohort': True,
             'env': {'LUMA_TARGET_ARCHITECTURE': arch, 'LUMA_RPM_BUILDER_DIRECT': '1', 'RPM_BUILD_NCPUS': NCPUS},
             'steps': [{'name': step, 'run': run}],
             'artifact': f'desktop-toolkit-{arch}',
             'paths': ['build/packages/**/RPMS/', 'build/packages/**/SRPMS/', 'build/packages/**/SHA256SUMS',
                       'build/SOURCE-REVISION', 'build/REUSED-TOOLKIT-PROVIDERS.json']}
            for arch in ('x86_64', 'aarch64')]


def cohort_record(out, record, job):
    """toolkit-cohort-<arch>.json for a passed toolkit build; its digest goes into the job's result."""
    import hashlib
    # collect() keeps the checkout's build/ prefix; GitHub's upload drops it (the admission's layout).
    artifact = f'{job["artifact"]}/build'
    stored = out / artifact
    files = {}
    for path in sorted(stored.rglob('*')):
        if path.is_symlink():
            raise SystemExit(f'refused: symlink in the toolkit upload: {path}')
        if path.is_file():
            files[str(path.relative_to(stored))] = hashlib.sha256(path.read_bytes()).hexdigest()
    revision = (stored / 'SOURCE-REVISION').read_text().strip()
    if revision != record['commit']:
        raise SystemExit(f'refused: toolkit upload built {revision}, not {record["commit"]}')
    providers = stored / 'REUSED-TOOLKIT-PROVIDERS.json'
    cohort = {'schema': 'org.projectluma.interim-toolkit-cohort/v1', 'commit': record['commit'], 'tree': record['tree'],
              'architecture': job['arch'], 'job': job['name'], 'image': job['image'], 'env': job['env'],
              'steps': job['steps'], 'artifact': artifact, 'built': job['result'].get('finished'),
              'log': job['result'].get('log'),
              'providers': json.loads(providers.read_text()) if providers.exists() else None, 'files': files}
    body = (json.dumps(cohort, indent=2, sort_keys=True) + '\n').encode()
    (out / f'toolkit-cohort-{job["arch"]}.json').write_bytes(body)
    job['result']['cohort_record_sha256'] = hashlib.sha256(body).hexdigest()
    job['result']['cohort_rpms'] = sum(1 for name in files if name.endswith('.rpm'))


def job_script(job):
    """The job as one bash script, run in the checkout inside its container."""
    lines = ['#!/bin/bash', 'set -uo pipefail', 'export LANG=C.UTF-8', 'cd "$JOB_SRC"',
             'git config --global --add safe.directory "*"', 'export PATH=/opt/interim-gh:$PATH']
    # The job's dnf cache is its own copy: keep what it downloads, so publish_dnf_cache can seed the next job.
    lines.append("{ mkdir -p /etc/dnf/libdnf5.conf.d && printf '[main]\\nkeepcache=True\\n' "
                 "> /etc/dnf/libdnf5.conf.d/90-interim-ci.conf; } 2>/dev/null")
    if job['kind'] == 'build':
        lines.append(f'dnf5 -y -q install {TOOLS} >/dev/null || exit 90')
    for i, step in enumerate(job['steps']):
        lines += [f'echo "::step {i} {step["name"]}"', '(set -e', step['run'], ')',
                  'rc=$?', f'echo "::result {i} $rc"', '[ $rc = 0 ] || exit $rc']
    return '\n'.join(lines) + '\n'


def collect(src, job, dest):
    """Copy the upload's paths, kept relative to the checkout as GitHub's artifact does."""
    found = 0
    for pattern in job['paths']:
        pattern = pattern.rstrip('/')
        for path in src.glob(pattern) if any(c in pattern for c in '*?[') else [src / pattern]:
            real = path.resolve()
            if not real.exists():
                continue
            rel = path.relative_to(src)
            # The noarch link stands for build/packages/<name>; store it by that name.
            if rel.parts[:2] == ('build', '.noarch-package'):
                rel = real.relative_to(src.resolve())
            target = dest / rel
            if real.is_dir():
                shutil.copytree(real, target, dirs_exist_ok=True)
                found += sum(1 for _ in real.rglob('*.rpm'))
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(real, target)
                found += real.name.endswith('.rpm')
    return found


def dnf_lock(seed, mode):
    """Readers copy the seed under LOCK_SH; publish swaps it under LOCK_EX."""
    import fcntl
    seed.parent.mkdir(parents=True, exist_ok=True)
    handle = open(seed.with_name(seed.name + '.lock'), 'a')
    fcntl.flock(handle, mode)
    return handle


def seed_dnf_cache(dest, seed=None):
    """dest = a private copy of the shared dnf cache (reflinks on XFS: no data copied)."""
    import fcntl
    seed = seed or DNF_CACHE
    shutil.rmtree(dest, ignore_errors=True)
    with dnf_lock(seed, fcntl.LOCK_SH):
        if seed.is_dir():
            subprocess.run(['cp', '-a', '--reflink=auto', str(seed), str(dest)], check=True)
    dest.mkdir(parents=True, exist_ok=True)


def prune_dnf_cache(cache, keep_days=None, cap=None):
    """Drop packages older than keep_days (mtime is the download) and partial files; all packages past cap."""
    keep_days = DNF_KEEP_DAYS if keep_days is None else keep_days
    cap = DNF_PACKAGES_CAP if cap is None else cap
    cutoff = time.time() - keep_days * 86400
    kept = []
    for path in cache.glob('*/packages/*'):
        if not path.is_file() or path.is_symlink() or not path.name.endswith('.rpm') or path.stat().st_mtime < cutoff:
            path.unlink()
        else:
            kept.append(path)
    if sum(path.stat().st_size for path in kept) > cap:
        for path in kept:
            path.unlink()


def publish_dnf_cache(cache, seed=None):
    """Make a passed job's dnf cache the new seed, keeping the seed's other packages; cache is consumed."""
    import fcntl
    seed = seed or DNF_CACHE
    incoming = seed.with_name(f'{seed.name}.in-{os.getpid()}')
    shutil.rmtree(incoming, ignore_errors=True)
    try:
        cache.rename(incoming)
    except OSError:  # another filesystem (exec-job's --work)
        subprocess.run(['cp', '-a', '--reflink=auto', str(cache), str(incoming)], check=True)
        shutil.rmtree(cache, ignore_errors=True)
    old = seed.with_name(f'{seed.name}.old-{os.getpid()}')
    with dnf_lock(seed, fcntl.LOCK_EX):
        if seed.is_dir():
            for rpm in seed.glob('*/packages/*.rpm'):
                target = incoming / rpm.relative_to(seed)
                if target.parent.is_dir() and not target.exists():
                    os.link(rpm, target)  # nothing writes the seed or this copy's links: jobs get reflinks
        prune_dnf_cache(incoming)
        if seed.is_dir():
            seed.rename(old)
        incoming.rename(seed)
    shutil.rmtree(old, ignore_errors=True)


def run_job(job, commit, origin, workdir, out):
    """Fresh checkout, the job's script in its image, artifacts into out."""
    jobdir = workdir / re.sub(r'[^A-Za-z0-9_.-]', '_', job['name'])
    src = jobdir / 'src'
    shutil.rmtree(jobdir, ignore_errors=True)
    jobdir.mkdir(parents=True)
    sh('git', 'clone', '-q', '--no-checkout', str(origin), str(src))
    sh('git', '-C', str(src), 'checkout', '-q', '--detach', commit)
    log = out / 'logs' / (re.sub(r'[^A-Za-z0-9_.-]', '_', job['name']) + '.log')
    log.parent.mkdir(parents=True, exist_ok=True)
    problem = stage_deps(job, commit, origin, src)
    if problem:
        log.write_text(f'# {job["name"]} at {commit}\nFAILED before the build: {problem}\n')
        shutil.rmtree(jobdir, ignore_errors=True)
        return {'status': 'fail', 'rc': None, 'started': now(), 'finished': now(), 'reason': problem,
                'log': str(log.relative_to(out))}
    script = jobdir / 'job.sh'
    script.write_text(job_script(job))
    dnf_cache = jobdir / 'dnf-cache'
    seed_dnf_cache(dnf_cache)
    cmd = ['podman', 'run', '--rm', '--security-opt', 'label=disable', '--pull=never',
           '--name', f'interim-ci-{commit[:8]}-{os.getpid()}',
           '-v', f'{jobdir}:{jobdir}', '-v', f'{dnf_cache}:/var/cache/libdnf5',
           '-v', f'{HERE}/gh:/opt/interim-gh/gh:ro', '-v', f'{HERE}/sync-noop:/opt/interim-gh/sync:ro',
           '-v', f'{GH_CACHE}:/opt/interim-gh/cache:ro',
           '-e', f'JOB_SRC={src}', '-e', 'LUMA_INTERIM_GH_CACHE=/opt/interim-gh/cache']
    if ARTIFACTS.is_dir():  # interim toolkit cohorts, admitted read-only (ci-arm.sh copies the pinned one)
        cmd += ['-v', f'{ARTIFACTS}:/opt/interim-artifacts:ro', '-e', 'LUMA_INTERIM_TOOLKIT=/opt/interim-artifacts']
    for key, value in job.get('env', {}).items():
        cmd += ['-e', f'{key}={value}']
    cmd += [job['image'], 'bash', str(script)]
    env = None
    if job['kind'] == 'build' and shutil.which('luma-heavy'):
        cmd = ['luma-heavy', 'nice', '-n', '5'] + cmd
        # CI builds take luma-heavy's CI lane: one at a time, beside one general build. The
        # priority lane starved every other build on the box while CI was busy.
        env = dict(os.environ, LUMA_HEAVY_LANE='ci')
    elif job['kind'] == 'build':
        cmd = ['nice', '-n', '5'] + cmd
    started = now()
    with log.open('w') as handle:
        handle.write(f'# {job["name"]} at {commit}\n# {shlex.join(cmd)}\n')
        handle.flush()
        rc = subprocess.run(cmd, stdout=handle, stderr=subprocess.STDOUT, env=env).returncode
    result = {'status': 'pass' if rc == 0 else 'fail', 'rc': rc, 'started': started, 'finished': now(),
              'log': str(log.relative_to(out))}
    if rc == 0:
        try:
            publish_dnf_cache(dnf_cache)
        except (OSError, subprocess.CalledProcessError) as error:  # a cache miss next time, not a failed job
            result['dnf_cache'] = f'not published: {error}'
    if rc == 0 and job['kind'] == 'build':
        for dep in job.get('deps', []):  # the staged pinned RPMs are inputs, not this job's upload
            shutil.rmtree(src / 'build/packages' / dep['dir'], ignore_errors=True)
        dest = out / job['artifact']
        shutil.rmtree(dest, ignore_errors=True)
        rpms = collect(src, job, dest)
        result['rpms'] = rpms
        if not rpms:
            result.update(status='fail', reason='upload found no RPMs (if-no-files-found: error)')
    if rc != 0:
        tail = log.read_text(errors='replace').splitlines()[-15:]
        result['tail'] = tail
    shutil.rmtree(jobdir, ignore_errors=True)
    return result


def new_pins(src, base, commit):
    """NEVRAs the commit pins that its base did not (every desktop target, as the nightly)."""
    preflight = module(HERE.parent / 'nightly-preflight.py', 'nightly_preflight')
    return sorted(preflight.pins(src, commit) - preflight.pins(src, base))


def coverage(out, record):
    """Where each newly pinned NEVRA was built, or why it has no build yet."""
    built = {rpm.name[:-4]: str(rpm.relative_to(out).parts[0]) for rpm in out.glob('*/**/*.rpm')}
    pending = any(job.get('result', {}).get('status') == 'pending' for job in record['jobs'])
    # An epoch is in the pin (NetworkManager-1:1.56.1-...) but never in the RPM's file name.
    file_name = lambda nevra: re.sub(r'-\d+:', '-', nevra, count=1)
    record['pins'] = {nevra: built.get(file_name(nevra)) or ('pending' if pending else 'unbuilt (no interim job; build on the server)')
                      for nevra in record.get('new_pins', [])}


def save(out, record, keep=()):
    """Write ci.json, keeping results another writer (ci-arm.sh via `record`) stored meanwhile."""
    import fcntl
    with open(out / 'ci.json.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = out / 'ci.json'
        if path.exists() and record.get('jobs'):
            disk = {job['name']: job.get('result') for job in json.loads(path.read_text()).get('jobs', [])}
            for job in record['jobs']:
                mine, theirs = job.get('result'), disk.get(job['name'])
                if job['name'] in keep:
                    continue
                if theirs and theirs.get('status') not in (None, 'pending') and (not mine or mine.get('status') == 'pending'):
                    job['result'] = theirs
        tmp = out / 'ci.json.tmp'
        tmp.write_text(json.dumps(record, indent=2) + '\n')
        tmp.replace(path)


def prune_images():
    """Drop dangling images (untagged, unused by any container) older than an hour, as ci-arm.sh does
    in the ARM VM after each run. The hour spares layers a concurrent build on this host just made."""
    try:  # podman waits on its storage lock while other builds hold it: never hold up the run's exit for long
        subprocess.run(['nice', '-n', '10', 'ionice', '-c3', 'podman', 'image', 'prune', '-f', '--filter', 'until=1h'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
    except subprocess.TimeoutExpired:
        pass


def ensure_check_image():
    if subprocess.run(['podman', 'image', 'exists', CHECK_IMAGE]).returncode != 0:
        subprocess.run(['nice', '-n', '10', 'ionice', '-c3', 'podman', 'build', '-q', '-t', CHECK_IMAGE, '-f',
                        str(HERE / 'Containerfile'), str(HERE)], check=True)


def cmd_run(args):
    commit = sh('git', '-C', str(REPO), 'rev-parse', '--verify', f'{args.commit}^{{commit}}').strip()
    base = sh('git', '-C', str(REPO), 'rev-parse', '--verify', f'{args.base or commit + "^1"}^{{commit}}').strip()
    out = ARTIFACTS / commit
    if not args.plan:
        out.mkdir(parents=True, exist_ok=True)
    workdir = WORK / f'{"plan" if args.plan else "run"}-{commit[:12]}'
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)
    os.umask(0o022)
    try:
        src = workdir / 'src'
        sh('git', 'clone', '-q', '--no-checkout', str(REPO), str(src))
        sh('git', '-C', str(src), 'checkout', '-q', '--detach', commit)
        changed = sh('git', '-C', str(src), 'diff', '--name-only', base, commit).split()
        record = {'schema': 'org.projectluma.interim-ci/v1', 'commit': commit, 'base': base,
                  'tree': sh('git', '-C', str(src), 'rev-parse', f'{commit}^{{tree}}').strip(),
                  'subject': sh('git', '-C', str(src), 'log', '-1', '--format=%s', commit).strip(),
                  'started': now(), 'changed': len(changed), 'jobs': []}
        try:
            builds = package_jobs(src, base, changed, full=args.full)
            jobs = source_checks(src) + builds + package_check_jobs(src, base, commit, changed, builds)
        except SystemExit as refusal:
            if args.plan:
                print(refusal)
                return 1
            record.update(status='fail', reason=str(refusal), finished=now())
            save(out, record)
            print(refusal)
            return 1
        arches = cohort_record_arches(src, base, changed)
        if arches is not None:  # builds of the other CPUs cannot change: their cohort record did not
            jobs = [job for job in jobs if job['arch'] in arches or
                    (job['kind'] in ('check', 'skip') and not job['name'].startswith('package-check/'))]
            base_ci = ARTIFACTS / base / 'ci.json'
            if base_ci.exists():
                names = {job['name'] for job in jobs}
                jobs += [job for job in owed_base_jobs(json.loads(base_ci.read_text()), arches) if job['name'] not in names]
            record['cohort_records_only'] = sorted(arches)
        record['jobs'] = jobs
        record['new_pins'] = new_pins(src, base, commit)
        view = check_view(src, commit, base)
        if view != commit:
            record['check_view'] = view
        if args.plan:
            for nevra in record['new_pins']:
                print(f'pin    {nevra}')
            for job in jobs:
                print(f'{job["kind"]:6} {job["name"]}' + (f'  -> {job["artifact"]}' if job.get('artifact') else '') +
                      (f'  ({job["reason"]})' if job.get('reason') else ''))
            return 0
        # --continue keeps what an earlier run of this commit settled (native failures rerun);
        # --reuse-builds takes passed package builds of an earlier merge of the same branch.
        prior = {}
        if args.resume_run and (out / 'ci.json').exists():
            for job in json.loads((out / 'ci.json').read_text()).get('jobs', []):
                result = job.get('result') or {}
                if result.get('status') in ('pass', 'skip') or (job['arch'] != os.uname().machine and result.get('status') == 'fail'):
                    prior[job['name']] = result
        reuse = {}
        if args.reuse_builds:
            first = sh('git', '-C', str(REPO), 'rev-parse', '--verify', f'{args.reuse_builds}^{{commit}}').strip()
            # A build is stale when main's own changes since the first merge select that job too.
            first_base = json.loads((ARTIFACTS / first / 'ci.json').read_text()).get('base') or \
                sh('git', '-C', str(REPO), 'rev-parse', f'{first}^1').strip()
            moved = sh('git', '-C', str(src), 'diff', '--name-only', first_base, base).split()
            stale = set()
            if moved:
                builds = package_jobs(src, first_base, moved, full=args.full)
                stale = {job['name'] for job in builds + package_check_jobs(src, first_base, base, moved, builds)}
            for job in json.loads((ARTIFACTS / first / 'ci.json').read_text()).get('jobs', []):
                if job['name'] in stale:
                    continue
                if job['kind'] == 'build' and job.get('result', {}).get('status') == 'pass':
                    reuse[job['name']] = (first, job)
        for job in jobs:
            if job['name'] in prior:
                job['result'] = prior[job['name']]
            elif job['name'] in reuse and reuse[job['name']][1]['artifact'] == job.get('artifact') and \
                    reuse[job['name']][1].get('deps') == job.get('deps'):  # package-check: same pinned inputs
                first, old = reuse[job['name']]
                shutil.copytree(ARTIFACTS / first / old['artifact'], out / job['artifact'], dirs_exist_ok=True)
                job['result'] = dict(old['result'], reused_from=first)
        # Other-CPU jobs are listed as pending at once, so ci-arm.sh can run them meanwhile.
        for job in jobs:
            if 'result' in job:
                continue
            if job['kind'] not in ('skip', 'fail') and job['arch'] != os.uname().machine:
                job['result'] = {'status': 'pending', 'reason': f'{job["arch"]} runs in the ARM VM (ci-arm.sh)'}
        save(out, record)
        ensure_check_image()
        for job in jobs:
            if 'result' in job:
                continue
            if job['kind'] == 'skip':
                job['result'] = {'status': 'skip', 'reason': job['reason']}
            elif job['kind'] == 'fail':
                job['result'] = {'status': 'fail', 'reason': job['reason']}
            elif job['arch'] != os.uname().machine:
                job['result'] = {'status': 'pending', 'reason': f'{job["arch"]} runs in the ARM VM (ci-arm.sh)'}
            elif args.only_checks and job['kind'] == 'build':
                job['result'] = {'status': 'pending', 'reason': '--only-checks'}
            else:
                print(f'{now()} {job["name"]} ...', flush=True)
                job['result'] = run_job(job, view if job['kind'] == 'check' else commit, workdir / 'src', workdir, out)
                print(f'{now()} {job["name"]} {job["result"]["status"]}', flush=True)
            save(out, record)
        return finish(out, record)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        if not args.plan:
            prune_images()


def finish(out, record, keep=()):
    states = [job.get('result', {}).get('status', 'running') for job in record['jobs']]
    record['status'] = ('fail' if 'fail' in states or record.get('reason')
                        else 'running' if 'running' in states
                        else 'pending' if 'pending' in states else 'pass')
    record['finished'] = now()
    coverage(out, record)
    save(out, record, keep)
    for nevra, where in record.get('pins', {}).items():
        print(f'pin      {nevra}: {where}')
    for job in record['jobs']:
        result = job.get('result', {})
        print(f'{result.get("status", "?"):8} {job["name"]}' + (f'  ({result["reason"]})' if result.get('reason') else ''))
    print(f'CI {record["status"].upper()} {record["commit"]}')
    return 0 if record['status'] == 'pass' else 2 if record['status'] == 'pending' else 1


def cmd_toolkit(args):
    """An interim toolkit cohort from a commit: x86_64 here, aarch64 left pending for ci-arm.sh."""
    commit = sh('git', '-C', str(REPO), 'rev-parse', '--verify', f'{args.commit}^{{commit}}').strip()
    out = ARTIFACTS / commit
    if (out / 'ci.json').exists():
        raise SystemExit(f'refused: {out} already holds a CI run; a cohort gets its own commit')
    out.mkdir(parents=True)
    workdir = WORK / f'toolkit-{commit[:12]}'
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)
    os.umask(0o022)
    try:
        src = workdir / 'src'
        sh('git', 'clone', '-q', '--no-checkout', str(REPO), str(src))
        sh('git', '-C', str(src), 'checkout', '-q', '--detach', commit)
        record = {'schema': 'org.projectluma.interim-ci/v1', 'commit': commit, 'base': None, 'kind': 'toolkit',
                  'tree': sh('git', '-C', str(src), 'rev-parse', f'{commit}^{{tree}}').strip(),
                  'subject': sh('git', '-C', str(src), 'log', '-1', '--format=%s', commit).strip(),
                  'started': now(), 'jobs': toolkit_jobs(src)}
        for job in record['jobs']:
            if job['arch'] != os.uname().machine:
                job['result'] = {'status': 'pending', 'reason': f'{job["arch"]} runs in the ARM VM (ci-arm.sh)'}
        save(out, record)
        for job in record['jobs']:
            if 'result' in job:
                continue
            print(f'{now()} {job["name"]} ...', flush=True)
            job['result'] = run_job(job, commit, workdir / 'src', workdir, out)
            if job['result']['status'] == 'pass':
                cohort_record(out, record, job)
            print(f'{now()} {job["name"]} {job["result"]["status"]}', flush=True)
            save(out, record)
        return finish(out, record)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        prune_images()


def cmd_cohort_pin(args):
    """The admission pin for a passed interim toolkit cohort: "interim" in
    config/os/desktop-toolkit-cohort.json. Both CPUs, or with --partial the
    ones that passed (the others stay owed: their admission refuses)."""
    record = json.loads((ARTIFACTS / args.commit / 'ci.json').read_text())
    if record.get('kind') != 'toolkit':
        raise SystemExit(f'{args.commit[:12]} is not an interim toolkit cohort run')
    records = {}
    for job in record['jobs']:
        result = job.get('result', {})
        if result.get('status') == 'pass' and result.get('cohort_record_sha256'):
            records[job['arch']] = result['cohort_record_sha256']
        elif not (args.partial and result.get('status') == 'pending'):
            raise SystemExit(f'{job["name"]}: {result.get("status", "not run")} (both CPUs must pass first)')
    if not records:
        raise SystemExit('no CPU of this cohort passed')
    pin = {'commit': record['commit'], 'records': dict(sorted(records.items()))}
    if args.write:
        path = Path(args.write)
        data = json.loads(path.read_text())
        data['interim'] = pin
        path.write_text(json.dumps(data, indent=2) + '\n')
    print(json.dumps(pin, sort_keys=True))
    return 0


def cmd_record(args):
    out = ARTIFACTS / args.commit
    record = json.loads((out / 'ci.json').read_text())
    hit = [job for job in record['jobs'] if job['name'] == args.job]
    if len(hit) != 1:
        raise SystemExit(f'no job {args.job}')
    result = json.loads(Path(args.result).read_text()) if args.result else {'status': args.status, 'finished': now()}
    if args.status:
        result['status'] = args.status
    if args.reason:
        result['reason'] = args.reason
    result['recorded_by'] = args.by
    hit[0]['result'] = result
    if result['status'] == 'skip' and hit[0]['kind'] == 'build' and not (args.reason or '').startswith('runs on aarch64 cohort pin'):
        # A skip "covered by" another commit's run holds only if some run built this commit's pins: on 20261207
        # luma-keyring 1.luma.5 aarch64 was skipped as covered by a run that built luma-connect-sync alone.
        coverage(out, record)
        arch = hit[0]['arch']
        orphans = [nevra for nevra, where in record.get('pins', {}).items()
                   if where.startswith('unbuilt') and nevra.endswith('.' + arch)
                   and not any(ARTIFACTS.glob(f'*/*/**/{re.sub(r"-[0-9]+:", "-", nevra, count=1)}.rpm'))]
        if orphans:
            raise SystemExit(f'refused: skipping {args.job} leaves {", ".join(orphans)} built nowhere; '
                             f'run it instead (ci-arm.sh {args.commit[:8]} {args.job})')
    if result['status'] == 'pass' and hit[0]['kind'] == 'build':
        if not list((out / hit[0]['artifact']).rglob('*.rpm')):
            raise SystemExit(f'refused: {out / hit[0]["artifact"]} holds no RPMs')
        if hit[0].get('toolkit_cohort'):
            cohort_record(out, record, hit[0])
    return finish(out, record, keep={args.job})


def cmd_show(args):
    record = json.loads((ARTIFACTS / args.commit / 'ci.json').read_text())
    if args.json:
        print(json.dumps(record, indent=2))
        return 0
    for job in record['jobs']:
        result = job.get('result', {})
        print(f'{result.get("status", "?"):8} {job["name"]}')
    print(f'CI {record.get("status", "running").upper()} {record["commit"]}')
    return 0


def cmd_exec_job(args):
    """Run one job from a ci.json elsewhere (the ARM VM): ci-arm.sh drives it."""
    record = json.loads(Path(args.record).read_text())
    job = next(job for job in record['jobs'] if job['name'] == args.job)
    out, workdir = Path(args.out), Path(args.work)
    out.mkdir(parents=True, exist_ok=True)
    workdir.mkdir(parents=True, exist_ok=True)
    os.umask(0o022)
    result = run_job(job, record['commit'], Path(args.origin), workdir, out)
    (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    print(f'{result["status"]} {job["name"]} ({result.get("rpms", 0)} RPMs)')
    return 0 if result['status'] == 'pass' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('run')
    run.add_argument('--commit', required=True)
    run.add_argument('--base')
    run.add_argument('--only-checks', action='store_true', help='source checks only; builds stay pending')
    run.add_argument('--continue', dest='resume_run', action='store_true',
                     help='keep passed results of an earlier run of this commit; rerun the rest')
    run.add_argument('--reuse-builds', metavar='COMMIT',
                     help='take passed package builds from the CI of an earlier merge of the same branch')
    run.add_argument('--full', action='store_true', help="GitHub's complete selection (inputs.env rebuilds all)")
    run.add_argument('--plan', action='store_true', help='print the jobs the change selects; run nothing')
    record = sub.add_parser('record')
    record.add_argument('--commit', required=True)
    record.add_argument('--job', required=True)
    record.add_argument('--status', choices=['pass', 'fail', 'pending', 'skip'])
    record.add_argument('--reason')
    record.add_argument('--result', help='result.json written by exec-job')
    record.add_argument('--by', default='ci-arm.sh')
    ex = sub.add_parser('exec-job')
    ex.add_argument('--record', required=True, help='ci.json')
    ex.add_argument('--job', required=True)
    ex.add_argument('--origin', required=True, help='git repo holding the commit')
    ex.add_argument('--work', required=True)
    ex.add_argument('--out', required=True)
    toolkit = sub.add_parser('toolkit')
    toolkit.add_argument('--commit', required=True)
    pin = sub.add_parser('cohort-pin')
    pin.add_argument('--commit', required=True)
    pin.add_argument('--write', help='config/os/desktop-toolkit-cohort.json to write the pin into')
    pin.add_argument('--partial', action='store_true', help='pin the CPUs that passed; pending ones stay owed')
    show = sub.add_parser('show')
    show.add_argument('--commit', required=True)
    show.add_argument('--json', action='store_true')
    args = parser.parse_args()
    if args.command in ('show', 'record', 'cohort-pin'):
        args.commit = sh('git', '-C', str(REPO), 'rev-parse', '--verify', f'{args.commit}^{{commit}}').strip()
    return {'run': cmd_run, 'toolkit': cmd_toolkit, 'cohort-pin': cmd_cohort_pin, 'record': cmd_record, 'show': cmd_show,
            'exec-job': cmd_exec_job}[args.command](args)


if __name__ == '__main__':
    sys.exit(main())
