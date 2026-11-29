#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Assemble a Linux aarch64 Try Luma directory on an x86_64 build host.

Arch-neutral content (launcher, Python app, data, notices) comes from an
assembled x86_64 portable directory. Native UI libraries come from a checkout
of the Luma Platform runtime for aarch64; the VM tool closure comes from an
aarch64 Fedora install root (dnf --forcearch, no scriptlets). Nothing built for
the target is executed: dependencies are resolved from ELF dynamic sections.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--template', type=Path, required=True, help='Assembled x86_64 portable directory')
p.add_argument('--runtime', type=Path, required=True, help='org.projectluma.Platform aarch64 checkout (contains files/)')
p.add_argument('--runtime-commit', required=True)
p.add_argument('--sysroot', type=Path, required=True, help='aarch64 Fedora install root with the tool packages')
p.add_argument('--pixbuf-prefix', type=Path, required=True,
               help='DESTDIR usr/ of build-tide-loaders.sh built for aarch64')
p.add_argument('--output', type=Path, required=True)
p.add_argument('--source', type=Path, help='Repository whose luma_tester replaces the template copy')
a = p.parse_args()

ARCH, MACHINE, LOADER = 'aarch64', 'AArch64', 'ld-linux-aarch64.so.1'
template, runtime_root, sysroot = a.template.resolve(), a.runtime.resolve(), a.sysroot.resolve()
runtime = runtime_root / 'files'
# The runtime is mounted at /usr; its absolute links name /usr/....
if not (runtime_root / 'usr').is_symlink():
    (runtime_root / 'usr').symlink_to('files')
pixbuf, dest = a.pixbuf_prefix.resolve(), a.output.resolve()
dest.mkdir(parents=True, exist_ok=False)
APP_PYTHON = ('luma_appkit', 'luma_tester')
SITE = 'usr/lib64/python3.14/site-packages'


def is_elf(path):
    with open(path, 'rb') as stream:
        return stream.read(4) == b'\x7fELF'


def dynamic(path):
    text = subprocess.check_output(['readelf', '-hdW', str(path)], text=True)
    machine = re.search(r'Machine:\s+(.*)', text).group(1).strip()
    if machine != MACHINE:
        raise RuntimeError(f'{path}: {machine}, expected {MACHINE}')
    return re.findall(r'\(NEEDED\).*?\[([^\]]+)\]', text)


def inside(root, path):
    """Resolve absolute PATH as seen from ROOT, following links without leaving ROOT."""
    parts, current, hops = list(Path(path).relative_to('/').parts), root, 0
    while parts:
        part = parts.pop(0)
        if part in ('', '.'):
            continue
        if part == '..':
            current = current.parent if current != root else root
            continue
        candidate = current / part
        if candidate.is_symlink():
            hops += 1
            if hops > 40:
                raise RuntimeError('Symlink loop: ' + str(path))
            target = Path(os.readlink(candidate))
            if target.is_absolute():
                current, parts = root, list(target.relative_to('/').parts) + parts
            else:
                parts = list(target.parts) + parts
            continue
        current = candidate
    return current


def find_library(root, dirs, name):
    for folder in dirs:
        candidate = root / folder.lstrip('/') / name
        if candidate.exists() or candidate.is_symlink():
            real = inside(root, '/' + str(candidate.relative_to(root)))
            if real.is_file():
                return real
    return None


def copy(source, relative):
    target = dest / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() or target.is_symlink():
        target.unlink()
    shutil.copy2(source, target, follow_symlinks=True)
    return target


# The portable flattens RUNPATH directories into usr/lib64.
RUNTIME_DIRS = ('/usr/lib64', '/usr/lib', '/usr/lib64/evolution-data-server')
SYSROOT_DIRS = ('/usr/lib64', '/usr/lib')

# 1. Arch-neutral content from the template.
skip_top = {'tools', 'python', 'build-receipt.json', 'tool-packages.json', 'GRAPHICS-STAGING.json'}
native = []
for path in sorted(template.rglob('*')):
    relative = path.relative_to(template)
    if relative.parts[0] in skip_top or path.is_dir() and not path.is_symlink():
        continue
    text = str(relative)
    app = (text.startswith(SITE + '/') and (relative.parts[4] in APP_PYTHON or
                                           len(relative.parts) == 5 and text.endswith('.css')))
    if text.startswith('usr/') and not text.startswith('usr/share/') and not app:
        native.append(relative)
        continue
    target = dest / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        target.symlink_to(os.readlink(path))
    else:
        shutil.copy2(path, target)

if a.source:
    tester = dest / SITE / 'luma_tester'
    shutil.rmtree(tester)
    shutil.copytree(a.source / 'src/luma-tester/luma_tester', tester,
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    identity = tester / '__init__.py'
    identity.write_text(identity.read_text().replace("DOWNLOAD_SOURCE = 'test'", "DOWNLOAD_SOURCE = 'tester'"))

# 2. Native UI closure: same paths from the aarch64 runtime, explicit overrides first.
overrides = {
    'usr/lib64/libgvnc-1.0.so.0': inside(sysroot, '/usr/lib64/libgvnc-1.0.so.0'),
    'usr/lib64/girepository-1.0/GVnc-1.0.typelib': sysroot / 'usr/lib64/girepository-1.0/GVnc-1.0.typelib',
    'usr/lib64/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-svg.so':
        pixbuf / 'lib64/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-svg.so',
}
for name in ('libgdk_pixbuf-2.0.so.0',):
    overrides['usr/lib64/' + name] = inside(pixbuf.parent, '/usr/lib64/' + name)
ui_sources = {}
missing = []
for relative in native:
    text = str(relative).replace('x86_64-linux-gnu', 'aarch64-linux-gnu').replace('linux_x86_64', 'linux_aarch64')
    if text == 'usr/lib64/ld-linux-x86-64.so.2':
        text = 'usr/lib64/' + LOADER
    if text in overrides:
        copy(overrides[text], text)
        ui_sources[text] = 'override:' + str(overrides[text])
        continue
    if (template / relative).is_symlink() and os.readlink(template / relative).startswith('../../tools/'):
        continue  # private graphics links are recreated below
    if re.fullmatch(r'usr/lib64/libgdk_pixbuf-2\.0\.so\.0\..*', text):
        continue  # replaced by the override's SONAME
    candidate = runtime / text.removeprefix('usr/')
    if text == 'usr/lib64/' + LOADER:
        candidate = runtime / 'lib' / LOADER
    if not (candidate.exists() or candidate.is_symlink()) and len(relative.parts) == 3 and text.startswith('usr/lib64/'):
        found = find_library(runtime_root, RUNTIME_DIRS, relative.name)
        if found:
            candidate = runtime / found.relative_to(runtime)
    if not (candidate.exists() or candidate.is_symlink()):
        if (template / relative).is_symlink() or re.search(r'\.so(\.[0-9]+)+$', text):
            # A version-named file or alias that the runtime names differently;
            # the SONAME closure below provides whatever is actually linked.
            continue
        missing.append(text)
        continue
    real = inside(runtime_root, '/usr/' + str(candidate.relative_to(runtime)))
    copy(real, text)
    ui_sources[text] = str(candidate.relative_to(runtime))

# Close the UI's ELF dependencies over the runtime (then the sysroot for gvnc).
ui = dest / 'usr/lib64'
pending = [path for path in dest.joinpath('usr').rglob('*') if path.is_file() and not path.is_symlink() and is_elf(path)]
seen, added = set(), []
while pending:
    path = pending.pop()
    if path in seen:
        continue
    seen.add(path)
    for name in dynamic(path):
        if (ui / name).exists():
            continue
        source = find_library(runtime_root, RUNTIME_DIRS, name) or \
            find_library(sysroot, SYSROOT_DIRS, name)
        if not source:
            raise RuntimeError(f'Unresolved UI dependency {name} of {path}')
        pending.append(copy(source, Path('usr/lib64') / name))
        added.append(name)
if missing:
    raise RuntimeError('Runtime lacks native files present in the template:\n' + '\n'.join(missing))

# 3. VM tool closure from the aarch64 Fedora root.
tools = ['qemu-system-aarch64', 'qemu-system-x86_64', 'qemu-img', 'ssh', 'ssh-keygen', 'rsync', 'xorriso']
seeds = [inside(sysroot, '/usr/bin/' + name) for name in tools]
modules = [sysroot / 'usr/lib64/qemu' / name for name in
           ('hw-display-virtio-gpu.so', 'hw-display-virtio-gpu-pci.so',
            'hw-display-virtio-gpu-gl.so', 'hw-display-virtio-gpu-pci-gl.so',
            'ui-egl-headless.so', 'ui-gtk.so', 'ui-opengl.so', 'audio-pipewire.so', 'hw-usb-host.so')]
audio = [sysroot / 'usr/lib64/pipewire-0.3' / ('libpipewire-module-' + name + '.so')
         for name in ('rt', 'protocol-native', 'client-node', 'client-device', 'adapter', 'metadata', 'session-manager')]
audio += [sysroot / 'usr/lib64/spa-0.2' / name for name in ('support/libspa-support.so', 'audioconvert/libspa-audioconvert.so')]
copy(sysroot / 'usr/share/pipewire/client.conf', 'tools/pipewire-config/client.conf')
graphics = [inside(sysroot, '/usr/lib64/' + name) for name in
            ('libEGL_mesa.so.0', 'libvulkan.so.1', 'libEGL.so.1', 'libGL.so.1', 'libGLX_mesa.so.0', 'libGLESv2.so.2')]
graphics_names = {path: name for path, name in zip(graphics, ('libEGL_mesa.so.0', 'libvulkan.so.1', 'libEGL.so.1',
                                                             'libGL.so.1', 'libGLX_mesa.so.0', 'libGLESv2.so.2'))}
for path in sorted((sysroot / 'usr/lib64').glob('libgallium-*.so')):
    graphics.append(path); graphics_names[path] = path.name
for metadata in sorted((sysroot / 'usr/share/vulkan/icd.d').glob('*_icd.aarch64.json')):
    data = json.loads(metadata.read_text())
    library = Path(data['ICD']['library_path']).name
    source = inside(sysroot, '/usr/lib64/' + library)
    graphics.append(source); graphics_names[source] = library
    data['ICD']['library_path'] = library
    target = dest / 'tools/vulkan' / metadata.name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data) + '\n')
dri = sorted((sysroot / 'usr/lib64/dri').glob('*_dri.so'))
for source in dri:
    copy(source, Path('tools/dri') / source.name)
copy(sysroot / 'usr/share/glvnd/egl_vendor.d/50_mesa.json', 'tools/egl/50_mesa.json')


def rpm_of(path):
    return subprocess.check_output(['rpm', '--root', str(sysroot), '-qf', '--qf',
                                    '%{NEVRA}\t%{SOURCERPM}\t%{LICENSE}\n',
                                    '/' + str(path.relative_to(sysroot))], text=True).strip()


packages = {}
copied = {}
for source in seeds + modules + graphics + audio + [inside(sysroot, '/usr/lib64/dri/' + d.name) for d in dri]:
    assert source.is_file(), source
    stack = [source]
    while stack:
        item = stack.pop()
        for name in dynamic(item):
            if name in copied:
                continue
            library = find_library(sysroot, SYSROOT_DIRS, name)
            if not library:
                raise RuntimeError(f'Missing tool dependency {name} of {item}')
            copied[name] = library
            copy(library, Path('tools/lib') / name)
            packages['/usr/lib64/' + name] = rpm_of(library)
            stack.append(library)
    packages['/' + str(source.relative_to(sysroot))] = rpm_of(source)
    if source in audio:
        if 'pipewire-0.3' in source.parts:
            copy(source, Path('tools/pipewire') / source.name)
        else:
            copy(source, Path('tools/spa') / source.relative_to(sysroot / 'usr/lib64/spa-0.2'))
    elif source in graphics_names:
        copy(source, Path('tools/lib') / graphics_names[source])
    elif source in modules:
        copy(source, Path('tools/modules') / source.name)
    elif source in seeds:
        copy(source, Path('tools/raw') / source.name)
copy(inside(sysroot, '/usr/lib/' + LOADER), Path('tools/lib') / LOADER)
packages['/usr/lib/' + LOADER] = rpm_of(inside(sysroot, '/usr/lib/' + LOADER))
for name, source in zip(tools, seeds):
    extra = ' -L "$tester_dir/tools/share/qemu"' if name.startswith('qemu-system-') else ''
    wrapper = dest / 'tools/bin' / name
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    wrapper.write_text('''#!/bin/sh
set -eu
tester_dir=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
unset LD_LIBRARY_PATH LD_PRELOAD LD_AUDIT __EGL_VENDOR_LIBRARY_DIRS
unset VK_ICD_FILENAMES VK_ADD_DRIVER_FILES VK_ADD_LAYER_PATH VK_ADD_IMPLICIT_LAYER_PATH
unset VK_INSTANCE_LAYERS VK_LOADER_LAYERS_ENABLE VK_LOADER_LAYERS_ALLOW
export QEMU_MODULE_DIR="$tester_dir/tools/modules"
export PIPEWIRE_MODULE_DIR="$tester_dir/tools/pipewire"
export SPA_PLUGIN_DIR="$tester_dir/tools/spa"
export PIPEWIRE_CONFIG_DIR="$tester_dir/tools/pipewire-config"
export __EGL_VENDOR_LIBRARY_FILENAMES="$tester_dir/tools/egl/50_mesa.json"
export LIBGL_DRIVERS_PATH="$tester_dir/tools/dri"
export __GLX_VENDOR_LIBRARY_NAME=mesa
export VK_LOADER_LAYERS_DISABLE='*'
export VK_LAYER_PATH="$tester_dir/tools/vulkan-layers"
export VK_IMPLICIT_LAYER_PATH="$tester_dir/tools/vulkan-layers"
export VK_DRIVER_FILES=$(printf '%s:' "$tester_dir"/tools/vulkan/*.json)
exec "$tester_dir/tools/lib/''' + LOADER + '" --inhibit-cache --library-path "$tester_dir/tools/lib" "$tester_dir/tools/raw/'
        + source.name + '"' + extra + ' "$@"\n')
    wrapper.chmod(0o755)
def copy_tree(folder, relative):
    """Copy a sysroot directory, resolving its links inside the sysroot; links to absent packages are dropped."""
    for path in sorted((sysroot / folder).rglob('*')):
        if path.is_dir() and not path.is_symlink():
            continue
        try:
            real = inside(sysroot, '/' + str(path.relative_to(sysroot)))
        except (RuntimeError, ValueError):
            continue
        if real.is_file():
            copy(real, Path(relative) / path.relative_to(sysroot / folder))


for name in ('qemu', 'seabios', 'ipxe'):
    copy_tree('usr/share/' + name, 'tools/share/' + name)
    if name != 'qemu':
        copy_tree('usr/share/' + name, 'tools/share/qemu')
# Fedora keeps network ROM aliases in a separate search directory.
for path in sorted((sysroot / 'usr/share/ipxe/qemu').glob('*.rom')):
    real = inside(sysroot, '/' + str(path.relative_to(sysroot)))
    copy(real, Path('tools/share/qemu') / path.name)
    packages['/' + str(real.relative_to(sysroot))] = rpm_of(real)
for arch, folder, names in (('ovmf', 'usr/share/edk2/ovmf', ('OVMF_CODE.fd', 'OVMF_VARS.fd')),
                            ('aarch64', 'usr/share/edk2/aarch64', ('QEMU_EFI.fd', 'QEMU_EFI-pflash.raw', 'vars-template-pflash.raw'))):
    for name in names:
        source = inside(sysroot, '/' + folder + '/' + name)
        copy(source, Path('tools/firmware') / arch / name)
        packages['/' + folder + '/' + name] = rpm_of(source)
for line in sorted(set(packages.values())):
    nevra = line.split('\t')[0]
    for name in subprocess.check_output(['rpm', '--root', str(sysroot), '-ql', nevra], text=True).splitlines():
        if name.startswith('/usr/share/licenses/') and (sysroot / name.lstrip('/')).is_file():
            copy(sysroot / name.lstrip('/'), Path('tools/licenses') / Path(name).relative_to('/usr/share/licenses'))
(dest / 'tool-packages.json').write_text(json.dumps(packages, indent=2, sort_keys=True) + '\n')

# 4. UI graphics: link the tools' Mesa build into the UI closure (as linux_graphics.py does),
#    then verify every UI ELF resolves inside the bundle.
tools_lib = dest / 'tools/lib'
(dest / 'tools/vulkan-layers').mkdir(exist_ok=True)
mesa = ['libEGL_mesa.so.0', 'libGLX_mesa.so.0', 'libGL.so.1', 'libGLESv2.so.2', 'libgbm.so.1']
mesa += [path.name for path in sorted(tools_lib.glob('libgallium-*.so'))]
mesa += [path.name for path in sorted(tools_lib.glob('libvulkan_*.so'))]
pending, checked, linked = list(mesa), set(), []
while pending:
    name = pending.pop()
    if name in checked:
        continue
    checked.add(name)
    target = ui / name
    if (target.exists() or target.is_symlink()) and name not in mesa:
        continue
    source = tools_lib / name
    if not source.is_file():
        raise RuntimeError('Missing private graphics dependency: ' + name)
    if target.exists() or target.is_symlink():
        target.unlink()
    target.symlink_to(os.path.relpath(source, ui))
    linked.append(name)
    pending.extend(dynamic(source))
for path in sorted(dest.joinpath('usr').rglob('*')):
    if path.is_file() and is_elf(path):
        for name in dynamic(path):
            if not (ui / name).exists():
                raise RuntimeError(f'{path} needs {name}, absent from usr/lib64')
for path in sorted(dest.joinpath('tools').rglob('*')):
    if path.is_file() and is_elf(path) and not {'firmware', 'share'} & set(path.parts):
        for name in dynamic(path):
            if not (tools_lib / name).exists():
                raise RuntimeError(f'{path} needs {name}, absent from tools/lib')

(dest / 'python').write_text('''#!/bin/sh
set -eu
tester_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
unset PYTHONHOME PYTHONPATH LD_LIBRARY_PATH LD_PRELOAD LD_AUDIT
exec "$tester_dir/usr/lib64/''' + LOADER + '''" --inhibit-cache --library-path "$tester_dir/usr/lib64" "$tester_dir/usr/bin/python3.14" "$tester_dir/bootstrap.py" "$@"
''')
(dest / 'python').chmod(0o755)
for path in dest.rglob('*'):
    if not path.is_symlink():
        path.chmod(0o755 if path.is_dir() or path.stat().st_mode & 0o111 else 0o644)
dest.chmod(0o755)
for path in dest.rglob('*'):
    if path.is_symlink() and not path.resolve().is_relative_to(dest) or path.is_symlink() and not path.exists():
        raise RuntimeError('Dangling or escaping link: ' + str(path))

parent = json.loads((template / 'build-receipt.json').read_text())
receipt = {key: parent[key] for key in ('schema', 'app_version', 'download_source', 'source_commit', 'image_mode', 'mobile_render_policy')
           if key in parent}
if a.source:
    receipt['source_commit'] = subprocess.check_output(['git', '-C', str(a.source), 'rev-parse', 'HEAD'], text=True).strip()
receipt.update({
    'host': 'linux-' + ARCH,
    'template_receipt_sha256': hashlib.file_digest((template / 'build-receipt.json').open('rb'), 'sha256').hexdigest(),
    'ui_runtime': {'ref': 'runtime/org.projectluma.Platform/aarch64/44', 'commit': a.runtime_commit},
    'ui_added_from_runtime': sorted(set(added)),
    'ui_graphics_closure': sorted(linked),
    'tool_packages': sorted({line.split('\t')[0] for line in packages.values()}),
    'files': [],
})
for path in sorted(dest.rglob('*')):
    if path.is_file() and not path.is_symlink():
        receipt['files'].append({'path': str(path.relative_to(dest)),
                                 'sha256': hashlib.file_digest(path.open('rb'), 'sha256').hexdigest(),
                                 'bytes': path.stat().st_size})
(dest / 'build-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n')
print('Assembled:', dest, len(receipt['files']), 'files', flush=True)
