#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Inside the builder container: check out LineageOS 23.2 + the Waydroid-ATV local
# manifest at exactly the revisions in config/android/candidates, without the
# excluded proprietary projects. /src is the tree, /luma is a Luma checkout.
set -euo pipefail
cd /src
BASE=9776e518de506f610218c4caa6c1fddff46873af
WAYDROID=dd850b3d341195f3a1924ce994d48d3f647988d6
if [ ! -d .repo ]; then
  repo init -q -u https://github.com/LineageOS/android -b lineage-23.2 --depth=1 --no-clone-bundle --git-lfs
fi
git -C .repo/manifests fetch -q --depth=1 origin "$BASE"
git -C .repo/manifests checkout -q "$BASE"
mkdir -p .repo/local_manifests && rm -f .repo/local_manifests/*.xml
for f in 00-remotes.xml 01-removes.xml 02-waydroid.xml; do
  curl -sfL "https://raw.githubusercontent.com/WayDroid-ATV/android_vendor_waydroid/$WAYDROID/manifest_scripts/manifests-36/$f" \
    -o .repo/local_manifests/$f
done
python3 - .repo/local_manifests/02-waydroid.xml /luma/config/android/candidates/lineage-23.2-intake.json <<'PY'
import json, sys, xml.etree.ElementTree as ET
path, intake = sys.argv[1:]
excluded = {p['path'] for p in json.load(open(intake))['excluded_projects']}
tree = ET.parse(path); root = tree.getroot()
for project in list(root.findall('project')):
    if project.get('path') in excluded: root.remove(project)
tree.write(path, encoding='utf-8', xml_declaration=True)
PY
repo manifest -o /tmp/resolved.xml
python3 /luma/scripts/android/android16/pin-manifest.py /tmp/resolved.xml \
  /luma/config/android/candidates/lineage-23.2-base-projects.json \
  /luma/config/android/candidates/lineage-23.2-intake.json > .repo/manifests/luma-pinned.xml
rm -f .repo/local_manifests/*.xml
repo init -q -b lineage-23.2 -m luma-pinned.xml --depth=1 --no-clone-bundle --git-lfs
repo sync -q -c -j8 --no-tags --no-clone-bundle --fail-fast --force-sync
repo manifest -r -o /src/luma-synced-manifest.xml
echo SYNC-OK
