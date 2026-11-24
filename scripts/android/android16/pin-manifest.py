#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Pin every project of a resolved repo manifest to the revisions recorded in
config/android/candidates (base inventory + local intake), drop the excluded
proprietary projects, and report anything the inventory does not cover.

  pin-manifest.py RESOLVED.xml BASE.json INTAKE.json > luma-pinned.xml
"""
import json
import sys
import xml.etree.ElementTree as ET

resolved, base, intake = sys.argv[1:4]
tree = ET.parse(resolved)
root = tree.getroot()
pins = {p['path']: p['revision'] for p in json.load(open(base))['projects']}
local = json.load(open(intake))
pins.update({p['path']: p['revision'] for p in local['projects']})
excluded = {p['path'] for p in local['excluded_projects']}
missing = []
for project in list(root.findall('project')):
    path = project.get('path') or project.get('name')
    if path in excluded:
        root.remove(project)
        continue
    if path in pins:
        if project.get('revision') and not project.get('upstream'):
            project.set('upstream', project.get('revision'))
        project.set('revision', pins[path])
    else:
        missing.append(path)
for path in missing:
    print(f'unpinned: {path}', file=sys.stderr)
tree.write(sys.stdout.buffer, encoding='utf-8', xml_declaration=True)
if missing:
    sys.exit(f'{len(missing)} projects have no pinned revision')
