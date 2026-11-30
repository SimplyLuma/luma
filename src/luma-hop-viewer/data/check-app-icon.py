#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The app icon is self-contained v4 art: a square 1024 canvas, no scripts, images or outside references."""
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
problems = []
if root.tag != '{http://www.w3.org/2000/svg}svg':
    problems.append('not an SVG')
if root.get('viewBox', '').split() != ['0', '0', '1024', '1024']:
    problems.append('viewBox is not 0 0 1024 1024')
for node in root.iter():
    tag = node.tag.rsplit('}', 1)[-1]
    if tag in {'script', 'foreignObject', 'image', 'style'}:
        problems.append(f'<{tag}> is not allowed')
    for key, value in node.attrib.items():
        name = key.rsplit('}', 1)[-1]
        if name.startswith('on'):
            problems.append(f'event handler {name}')
        if name == 'href' and not value.startswith('#'):
            problems.append(f'outside reference {value}')
ids = [n.get('id') for n in root.iter() if n.get('id')]
if len(ids) != len(set(ids)):
    problems.append('duplicate ids')
if problems:
    sys.exit(f'{sys.argv[1]}: ' + '; '.join(problems))
print(f'{sys.argv[1]}: ok')
