#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
#
# Image build step 2b: built-in Mods. Runs inside `podman build` after the
# package and policy steps, with the source checkout at /run/luma/source and
# the verified package repository at /run/luma/packages.
#
# Every built-in Mod (config/mods/<name>/mod.json) whose capability the
# profile enables was installed by the package step in the same transaction as
# the base, so it is resolved against exactly this base. This step moves the
# Mod's files out of the base into its own layers:
#
#   /usr/lib/luma/mods/available/sysext/<name>.raw   systemd-sysext (/usr)
#
# The layer is a squashfs image, never a directory: a directory below /usr
# cannot be an overlay lower layer next to /usr itself (overlayfs refuses
# overlapping layers with ELOOP). finalize-image.sh packs it (--refresh) once
# extension-release exists, labelled with the image policy's contexts for the
# paths the files take once merged.
#
# There is no configuration extension: systemd-confext mounts /etc read-only
# and noexec, its mutable mode sends every later /etc write to
# /var/lib/extensions.mutable instead of the deployment's /etc (outside the
# OSTree three-way merge), and an upper layer on the real /etc is refused
# because / is composefs (proven on a 20261204.1 VM). A Mod's units and
# drop-ins under /etc/systemd go to the sysext's vendor unit directories; any
# other /etc file must be declared in mod.json "etc_files" with the reason it
# is not needed in /etc, and is kept in the sysext as its factory default
# (/usr/share/factory/etc/...). A Mod never writes /etc.
#
# drops the Mod's packages from the base rpm database (the manifest records
# them), and writes the manifest /usr/share/luma/mods/builtin/<name>.json with
# each layer's computed file list. The Mod's large data (data packages, which
# the package step never installs) becomes a signed OSTree ref at export.
# Enabling is a symlink in /etc/extensions; a default-on Mod ships that link in
# the image's /etc.

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

SRC = Path(os.environ.get('LUMA_SOURCE', '/run/luma/source'))
PACKAGES = Path(os.environ.get('LUMA_PACKAGES', '/run/luma/packages'))
ROOT = Path(os.environ.get('LUMA_IMAGE_ROOT', '/'))
AVAILABLE = '/usr/lib/luma/mods/available'
BUILTIN = '/usr/share/luma/mods/builtin'
DESKTOP_OFFERS = '/usr/share/luma/mods/desktops'
RPMFILE_GHOST = 1 << 6
TSV_FORMAT = '%{NAME}\t%{EPOCHNUM}\t%{VERSION}\t%{RELEASE}\t%{ARCH}\t%{SHA256HEADER}\t%{SOURCERPM}\t%{LICENSE}\n'


def fail(message):
    raise SystemExit(f'error: built-in Mods: {message}')


def rpm(*args):
    return subprocess.run(['rpm', *args], check=True, text=True, capture_output=True).stdout


def at(path):
    return ROOT / str(path).lstrip('/')


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


sys.path.insert(0, str(SRC / 'scripts/os/lib'))
from desktop_target import profile as desktop_profile  # noqa: E402


def owners_map():
    owners = {}
    for line in rpm('-qa', '--qf', '[%{FILENAMES}\t%{NAME}\n]').splitlines():
        path, _, name = line.rpartition('\t')
        if path:
            owners.setdefault(path, set()).add(name)
    return owners


def check_closure(spec, names):
    """The base must not depend on the Mod: no package outside the Mod may
    require anything a Mod package provides."""
    problems = []
    for name in names:
        for provide in sorted(set(line.split(' ', 1)[0] for line in rpm('-q', '--provides', name).splitlines())):
            result = subprocess.run(['rpm', '-q', '--whatrequires', provide, '--qf', '%{NAME}\n'],
                                    text=True, capture_output=True)
            for requirer in result.stdout.splitlines():
                requirer = requirer.strip()
                if requirer and not requirer.startswith('no package ') and requirer not in names:
                    problems.append(f'{requirer} requires {provide} from {name}')
    if problems:
        fail(f'{spec["name"]}: base packages depend on the Mod: ' + '; '.join(sorted(set(problems))))


def layer_destination(spec, path):
    """Where a base path goes: a /usr path into the sysext, systemd units and
    drop-ins under /etc into the sysext's vendor unit directories, declared
    other /etc files into the sysext's factory defaults."""
    name = spec['name']
    if path.startswith('/usr/'):
        return 'sysext', f'{AVAILABLE}/sysext/{name}{path}'
    for scope in ('system', 'user'):
        prefix = f'/etc/systemd/{scope}/'
        if path.startswith(prefix):
            return 'sysext', f'{AVAILABLE}/sysext/{name}/usr/lib/systemd/{scope}/{path[len(prefix):]}'
    if path.startswith('/etc/'):
        if path not in spec.get('etc_files', {}):
            fail(f'{name}: {path} is an /etc file the Mod does not declare in etc_files; a Mod never writes /etc')
        return 'factory', f'{AVAILABLE}/sysext/{name}/usr/share/factory{path}'
    return None, None


def make_parents(base_path, destination):
    """Create the destination's parent directories with the modes of the
    matching base directories (0755 where the base has none)."""
    parts = Path(destination).parent.parts
    current = Path('/')
    for part in parts[1:]:
        current = current / part
        if at(current).is_dir():
            continue
        mode = 0o755
        relative = str(current)
        prefix = f'{AVAILABLE}/sysext/'
        if relative.startswith(prefix):
            tail = relative[len(prefix):].partition('/')[2]
            if tail.startswith('usr/share/factory/etc'):
                tail = tail.removeprefix('usr/share/factory/')
            if tail and at('/' + tail).is_dir():
                mode = stat.S_IMODE(at('/' + tail).lstat().st_mode)
        at(current).mkdir(mode=mode)
        os.chmod(at(current), mode)


def move(spec, path, moved, layers):
    kind, destination = layer_destination(spec, path)
    if kind is None:
        fail(f'{spec["name"]}: {path} is outside /usr and /etc; a Mod keeps state only in its declared directories')
    if at(destination).exists() or at(destination).is_symlink():
        fail(f'{spec["name"]}: {destination} already exists')
    make_parents(path, destination)
    os.rename(at(path), at(destination))
    moved[path] = destination
    layers[kind].add(destination)


def unit_links(spec, moved, layers):
    """Enablement symlinks under /etc/systemd that point at a moved unit move
    into the sysext's vendor .wants directories."""
    for scope in ('system', 'user'):
        top = at(f'/etc/systemd/{scope}')
        if not top.is_dir():
            continue
        for link in sorted(top.rglob('*')):
            if not link.is_symlink():
                continue
            path = '/' + str(link.relative_to(ROOT))
            target = os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(link)))
            if target in moved:
                move(spec, path, moved, layers)


def remove_empty_dirs(spec, directories, owners, names, removed):
    for directory in sorted(directories, key=lambda value: value.count('/'), reverse=True):
        if (owners.get(directory, set()) - names) or not at(directory).is_dir() or at(directory).is_symlink():
            continue
        if directory.startswith('/var/'):
            continue
        if not any(at(directory).iterdir()):
            at(directory).rmdir()
            removed.append(directory)


def file_list(top):
    entries = []
    base = at(top)
    for path in sorted(base.rglob('*')):
        relative = '/' + str(path.relative_to(base))
        info = path.lstat()
        entry = {'path': relative, 'mode': f'{stat.S_IMODE(info.st_mode):04o}'}
        if stat.S_ISLNK(info.st_mode):
            entry.update(type='symlink', target=os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            entry.update(type='directory')
        else:
            entry.update(type='file', size=info.st_size, sha256=sha256(path))
        entries.append(entry)
    return entries


def release_env():
    values = {}
    for line in (SRC / 'config/os/release.env').read_text().splitlines():
        key, sep, value = line.partition('=')
        if sep and key.strip() and not key.startswith('#'):
            values[key.strip()] = value.strip().strip('"')
    return values


def data_bindings(data, architecture):
    """The refs a data commit is bound to: the data ref on every OS channel,
    so one commit serves every channel and a device can rebuild it exactly."""
    env = release_env()
    refs = [data['ref'].format(major=env['LUMA_OS_MAJOR'], arch=architecture, channel=channel)
            for channel in env['LUMA_OS_CHANNELS'].split()]
    return {'bound_refs': sorted(refs), 'collection_id': env['LUMA_OS_COLLECTION_ID']}


def data_files(spec, data, architecture):
    """The data package's file digests from its RPM header, so the image (and
    the OS commit signature over it) pins exactly which payload the Mod uses."""
    candidates = sorted((PACKAGES / 'Packages').glob(f'{data["package"]}-[0-9]*.{architecture}.rpm'))
    candidates = [path for path in candidates
                  if rpm('-qp', '--nosignature', '--qf', '%{NAME}', str(path)) == data['package']]
    if len(candidates) != 1:
        fail(f'{spec["name"]}: expected one pinned {data["package"]} for {architecture}, found {len(candidates)}')
    package = candidates[0]
    header = rpm('-qp', '--nosignature', '--qf',
                 '%{NAME}-%{EPOCH}:%{VERSION}-%{RELEASE}.%{ARCH}\t%{SHA256HEADER}\t%{BUILDTIME}\n', str(package))
    nevra, header_sha, buildtime = header.strip().split('\t')
    nevra = nevra.replace('-(none):', '-')
    files = []
    root = data['package_root'].rstrip('/') + '/'
    for line in rpm('-qp', '--nosignature', '--qf', '[%{FILENAMES}\t%{FILEDIGESTS}\t%{FILESIZES}\t%{FILEMODES:octal}\n]',
                    str(package)).splitlines():
        path, digest, size, mode = line.split('\t')
        if path.startswith(root) and digest:
            files.append({'name': path[len(root):], 'sha256': digest, 'size': int(size),
                          'mode': f'{int(mode, 8) & 0o7777:04o}'})
    if not files:
        fail(f'{spec["name"]}: {data["package"]} has no files under {data["package_root"]}')
    algorithm = rpm('-qp', '--nosignature', '--qf', '%{FILEDIGESTALGO}', str(package)).strip()
    if algorithm != '8':
        fail(f'{spec["name"]}: {data["package"]} file digests are not SHA-256 (algorithm {algorithm})')
    return {'nevra': nevra, 'header_sha256': header_sha, 'buildtime': int(buildtime),
            'files': sorted(files, key=lambda item: item['name'])}


def build(spec, architecture, profile_name):
    name = spec['name']
    names = set(spec['packages'])
    missing = [package for package in sorted(names)
               if subprocess.run(['rpm', '-q', package], capture_output=True).returncode]
    if missing:
        fail(f'{name}: Mod packages are not installed: {", ".join(missing)}')
    for data in spec.get('data', []):
        if not subprocess.run(['rpm', '-q', data['package']], capture_output=True).returncode:
            fail(f'{name}: data package {data["package"]} must not be installed in the image')
    check_closure(spec, names)
    owners = owners_map()
    inventory = rpm('-q', '--qf', TSV_FORMAT, *sorted(names)).splitlines()
    moved, layers, shared, var_dirs, directories, removed_dirs = {}, {'sysext': set(), 'factory': set()}, [], [], set(), []
    for package in sorted(names):
        for line in rpm('-q', '--qf', '[%{FILENAMES}\t%{FILEFLAGS}\n]', package).splitlines():
            path, flags = line.rsplit('\t', 1)
            if not path or path in moved:
                continue
            if int(flags) & RPMFILE_GHOST:
                continue
            if owners.get(path, set()) - names:
                shared.append(path)
                continue
            node = at(path)
            if not node.exists() and not node.is_symlink():
                fail(f'{name}: {path} from {package} is missing from the image')
            if node.is_dir() and not node.is_symlink():
                if path.startswith('/var/'):
                    info = node.lstat()
                    var_dirs.append((path, f'{stat.S_IMODE(info.st_mode):04o}'))
                else:
                    directories.add(path)
                continue
            if path.startswith('/var/'):
                fail(f'{name}: {path} is a file under /var; Mod state is created by tmpfiles')
            move(spec, path, moved, layers)
    for path in spec.get('moved_paths', []):
        if not at(path).exists():
            fail(f'{name}: declared path {path} is missing from the image')
        move(spec, path, moved, layers)
    unit_links(spec, moved, layers)
    remove_empty_dirs(spec, directories, owners, names, removed_dirs)
    sysext = f'{AVAILABLE}/sysext/{name}'
    undeclared = sorted(set(spec.get('etc_files', {})) - set(moved))
    if undeclared:
        fail(f'{name}: etc_files lists paths the Mod packages do not carry: {", ".join(undeclared)}')
    at(sysext).mkdir(parents=True, exist_ok=True)
    # /var: the Mod's packages create directories only; the Mod's own tmpfiles
    # recreate them while it is merged (the base's /var conversion never sees them).
    if var_dirs:
        tmpfiles = at(f'{sysext}/usr/lib/tmpfiles.d/luma-mod-{name}-var.conf')
        tmpfiles.parent.mkdir(parents=True, exist_ok=True)
        tmpfiles.write_text(''.join(f'd {path} {mode} root root - -\n' for path, mode in sorted(var_dirs)))
        for path, _ in sorted(var_dirs, key=lambda item: item[0].count('/'), reverse=True):
            if at(path).is_dir() and not any(at(path).iterdir()):
                at(path).rmdir()
            elif at(path).exists():
                fail(f'{name}: {path} is not empty at build time')
    extra = SRC / 'config/mods' / name / 'layer/sysext'
    if extra.is_dir():
        shutil.copytree(extra, at(sysext), symlinks=True, dirs_exist_ok=True)
    data_records = []
    for data in spec.get('data', []):
        record = dict(data)
        record.update(data_files(spec, data, architecture))
        record.update(data_bindings(data, architecture))
        link = at(f'{sysext}{data["link"]}')
        if link.exists() or link.is_symlink():
            fail(f'{name}: data link {data["link"]} collides with a packaged path')
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(f'{data["checkout"]}/current', link)
        data_records.append(record)
    # Out of the base rpm database: the manifest is the record from here on.
    subprocess.run(['rpm', '-e', '--justdb', '--nodeps', '--noscripts', '--notriggers', *sorted(names)], check=True)
    units, dbus_names = [], []
    for entry in file_list(sysext):
        path = entry['path']
        if path.startswith(('/usr/lib/systemd/system/', '/usr/lib/systemd/user/')) and entry['type'] != 'directory':
            units.append(path)
        if path.startswith('/usr/share/dbus-1/') and path.endswith('.service'):
            dbus_names.append(Path(path).stem)
    state_dirs = spec.get('state_directories', [])
    for path in state_dirs:
        if not path.startswith('/var/lib/') or os.path.normpath(path) != path or path.count('/') < 3:
            fail(f'{name}: state directory {path} must be one directory below /var/lib')
    runtime_files = spec.get('runtime_files', {})
    for path in runtime_files:
        if not path.startswith('/var/lib/') or os.path.normpath(path) != path or at(path).exists() \
                or any(path.startswith(f'{directory}/') for directory in state_dirs):
            fail(f'{name}: run-time file {path} must be a file under /var/lib that the image does not carry')
    special_modes = spec.get('special_modes', {})
    for path, declared in special_modes.items():
        if not path.startswith(('/usr/', '/opt/')) or os.path.normpath(path) != path \
                or not isinstance(declared, dict) or not declared.get('reason') \
                or not isinstance(declared.get('mode'), str) or not set(declared['mode']) <= set('01234567'):
            fail(f'{name}: special mode of {path} needs a path in the layer, an octal "mode" and a "reason"')
    manifest = {
        'schema': 'org.projectluma.builtin-mod-manifest/v1',
        'id': spec['id'], 'name': name, 'kind': spec['kind'], 'title': spec['title'],
        'summary': spec.get('summary', ''),
        # Per-person data (relative to each home) and launchers the Mod's apps
        # leave there: kept or deleted on removal, as the person chooses.
        'user_data': spec.get('user_data', []), 'user_launchers': spec.get('user_launchers', []),
        'architecture': architecture, 'profile': profile_name,
        'default_enabled': bool(spec.get('default_enabled')),
        'packages': [dict(zip(('name', 'epoch', 'version', 'release', 'arch', 'sha256header', 'sourcerpm', 'license'),
                              line.split('\t'))) for line in inventory],
        'layers': {
            'sysext': {'path': sysext, 'enable': f'/etc/extensions/{name}', 'files': file_list(sysext)},
        },
        'units': sorted(units),
        'etc_files': {path: {'factory': moved[path], 'reason': reason}
                      for path, reason in sorted(spec.get('etc_files', {}).items())},
        'dbus_names': sorted(set(dbus_names)),
        # Packaged /var directories, the ones the Mod's programs create at run
        # time (declared in the spec), then the data checkouts.
        'state_directories': sorted({path for path, _ in var_dirs} | set(state_dirs))
        + [data['checkout'] for data in spec.get('data', [])],
        # Files the Mod's programs write at fixed paths outside its own
        # directories: removed with the Mod, whether or not its data is kept.
        'runtime_files': dict(sorted(runtime_files.items())),
        'shared_with_base': sorted(shared),
        'removed_base_directories': sorted(removed_dirs),
        'data': data_records,
        'base_carried': spec.get('base_carried', {}),
        # setuid, setgid, world-writable or non-root files the layer may carry
        # (layer_guard.py refuses every other one).
        'special_modes': dict(sorted(special_modes.items())),
    }
    out = at(f'{BUILTIN}/{name}.json')
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=1, sort_keys=True) + '\n')
    if spec.get('default_enabled'):
        for layer in manifest['layers'].values():
            link = at(layer['enable'])
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(layer['path'], link)
    print(f'Mod {name}: {len(inventory)} packages, {len(layers["sysext"])} sysext and '
          f'{len(layers["factory"])} declared /etc files kept as factory defaults, {len(shared)} shared paths kept, '
          f'{len(data_records)} data refs')


def labeller():
    import selinux
    config = at('/etc/selinux/config').read_text()
    policy = next((line.split('=', 1)[1].strip() for line in config.splitlines()
                   if line.startswith('SELINUXTYPE=')), 'targeted')
    option = selinux.selinux_opt()
    option.type = selinux.SELABEL_OPT_PATH
    option.value = str(at(f'/etc/selinux/{policy}/contexts/files/file_contexts'))
    handle = selinux.selabel_open(selinux.SELABEL_CTX_FILE, option, 1)

    def label(path, mode):
        result, context = selinux.selabel_lookup(handle, path, stat.S_IFMT(mode))
        if result != 0 or not context:
            fail(f'no SELinux context for {path}')
        return context
    return label


def pack(directory, image):
    """Squashfs image of a layer directory: same bytes for the same tree, file
    owners and modes kept, times zeroed (as in an OSTree commit), only the
    SELinux labels of the merged paths as extended attributes."""
    label = labeller()
    base = at(directory)
    lines = []
    for path in [base, *sorted(base.rglob('*'))]:
        relative = '/' + str(path.relative_to(base)) if path != base else '/'
        if '"' in relative or '\n' in relative:
            fail(f'{directory}: unsupported file name {relative!r}')
        lines.append(f'"{relative}" x security.selinux={label(relative, path.lstat().st_mode)}\n')
    pseudo = at(f'{image}.pseudo')
    pseudo.write_text(''.join(lines))
    try:
        subprocess.run(['mksquashfs', str(base), str(at(image)), '-noappend', '-quiet', '-no-progress',
                        '-reproducible', '-mkfs-time', '0', '-all-time', '0',
                        '-xattrs-exclude', '.*', '-pf', str(pseudo)], check=True)
    finally:
        pseudo.unlink()


def source_module(name, path):
    """A module of this source tree."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, SRC / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def refresh():
    """Recompute each manifest's layer file lists (finalize-image.sh adds the
    extension-release files once os-release exists), then pack each layer
    directory into its image and point the manifest and enable link at it.
    Each image must pass the layer guard against this image's own tree, the
    check the engine repeats before every merge."""
    guard = source_module('luma_mods_layer_guard', 'src/luma-mods/luma_mods/layer_guard.py')
    bytecode = source_module('prepare_python_bytecode', 'scripts/os/lib/prepare_python_bytecode.py')
    for path in sorted(at(BUILTIN).glob('*.json')):
        manifest = json.loads(path.read_text())
        for layer in manifest['layers'].values():
            if not at(layer['path']).is_dir():
                continue
            # The packages' Python caches name times that pack() takes away: valid for a source of time 0.
            bytecode.prepare([at(layer['path'])], top=at(layer['path']))
            layer['files'] = file_list(layer['path'])
            image = f'{layer["path"]}.raw'
            pack(layer['path'], image)
            shutil.rmtree(at(layer['path']))
            enable = f'{layer["enable"]}.raw'
            if os.path.lexists(at(layer['enable'])):
                at(layer['enable']).unlink()
                os.symlink(image, at(enable))
            layer.update(path=image, enable=enable, sha256=sha256(at(image)), size=at(image).stat().st_size)
            problems = guard.check_layer(at(image), guard.RootBase(ROOT), manifest)
            if problems:
                fail(f'{manifest["name"]}: the layer would change the base: ' + '; '.join(problems[:10]))
        path.write_text(json.dumps(manifest, indent=1, sort_keys=True) + '\n')


PRESENTATIONS = ('desktop', 'tablet', 'mobile')


def conf_presentations(conf):
    """desktop-mod.conf's PRESENTATIONS=(...) (shell assignments only): where the Mods engine offers the
    Mod (ListDesktops lists it where the device's presentation profile is one of them). A desktop is
    (desktop tablet), the default; a mobile shell (mobile tablet)."""
    found = re.findall(r'^PRESENTATIONS=\(([^)]*)\)\s*(?:#.*)?$', conf.read_text(), re.M)
    if not found:
        return ['desktop', 'tablet']
    values = found[-1].split()
    if not values or any(value not in PRESENTATIONS for value in values) or len(set(values)) != len(values):
        fail(f'{conf}: PRESENTATIONS must name some of {", ".join(PRESENTATIONS)}, each once')
    return values


def desktop_offers():
    """The desktop Mods this OS offers (config/mods/<name>/desktop-mod.conf): one record each in
    /usr/share/luma/mods/desktops, covered by the OS commit's signature. Their layers are not in the image:
    export builds each against the OS commit and publishes it signed on its own ref beside the OS ref
    (scripts/os/export-desktop-mods.sh), and the Mods engine downloads it when it is turned on
    (src/luma-mods/luma_mods/mod_refs.py)."""
    target = at(DESKTOP_OFFERS)
    shutil.rmtree(target, ignore_errors=True)
    for conf in sorted((SRC / 'config/mods').glob('*/desktop-mod.conf')):
        name = conf.parent.name
        declared = json.loads((conf.parent / 'manifest.json').read_text())
        for key in ('id', 'title', 'summary'):
            if not isinstance(declared.get(key), str) or not declared[key]:
                fail(f'{conf.parent}/manifest.json: "{key}" is missing')
        offer = {'schema': 'org.luma.desktop-mod-offer/v1', 'name': name, 'kind': 'desktop',
                 'id': declared['id'], 'title': declared['title'], 'summary': declared['summary'],
                 'presentations': conf_presentations(conf),
                 'ref': 'luma/mods/{major}/{arch}/' + name + '/{channel}'}
        target.mkdir(mode=0o755, parents=True, exist_ok=True)
        (target / f'{name}.json').write_text(json.dumps(offer, indent=1, sort_keys=True) + '\n')
        os.chmod(target / f'{name}.json', 0o644)


def main():
    if sys.argv[1:] == ['--refresh']:
        refresh()
        return
    architecture = os.environ.get('LUMA_TARGET_ARCHITECTURE') or os.uname().machine
    profile_name = os.environ.get('LUMA_OS_PROFILE', 'full')
    selection = desktop_profile(SRC, architecture, profile_name)
    for path in sorted((SRC / 'config/mods').glob('*/mod.json')):
        spec = json.loads(path.read_text())
        if spec.get('schema') != 'org.projectluma.builtin-mod/v1' or spec.get('name') != path.parent.name:
            fail(f'{path} is not a built-in Mod spec for {path.parent.name}')
        if not selection['capabilities'].get(spec['capability']):
            continue
        build(spec, architecture, profile_name)
    desktop_offers()


if __name__ == '__main__':
    main()
