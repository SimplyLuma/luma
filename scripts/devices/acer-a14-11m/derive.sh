#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Acer Aspire 14 AI (A14-11M) install medium, step 1: the A14-11M commit.
# The generic ARM nightly commit with kernel-acer-a14-11m in place of Fedora's
# kernel, committed to a private repository with an offline static delta from
# the generic commit (the medium installs the generic commit, then applies it).
# Runs on an x86_64 build host without executing aarch64 code: the RPM is
# unpacked, the rpmdb is edited with the host's rpm (--justdb --noscripts),
# depmod runs from the host, and the initramfs is the generic commit's own
# (dracut, non-hostonly) with its kernel modules swapped for the same modules
# of the new kernel plus their dependencies.
# usage: derive.sh WORKDIR GENERIC_REPO GENERIC_COMMIT KERNEL_RPM
set -euo pipefail
W=$(realpath -e "$1"); R=$(realpath -e "$2"); C=$3; RPM=$(realpath -e "$4")
D=$W/derive; T=$D/tree; P=$D/repo
REF=luma/1/aarch64/acer-a14-11m/local
K=$(rpm -qp --qf '[%{FILENAMES}\n]' "$RPM" | sed -n 's|^/usr/lib/modules/\([^/]*\)/vmlinuz$|\1|p')
[ -n "$K" ] || { echo "no vmlinuz in $RPM" >&2; exit 1; }
date -u +"derive: start %FT%TZ (kernel $K)"
rm -rf "$D"; mkdir -p "$D"
ostree --repo="$R" checkout "$C" "$T"
[ ! -e "$T/etc" ]
OLDK=$(cd "$T/usr/lib/modules" && ls)
[ "$(echo "$OLDK" | wc -l)" = 1 ]
cp "$T/usr/lib/modules/$OLDK/initramfs.img" "$D/generic-initramfs.img"

# 1. kernel files
rm -rf "$T/usr/lib/modules/$OLDK"
(cd "$T" && rpm2cpio "$RPM" | cpio -idmu --quiet)
test -s "$T/usr/lib/modules/$K/vmlinuz" && test -s "$T/usr/lib/modules/$K/devicetree"

# 2. rpmdb (host rpm on the tree's database; no scriptlets run)
rpm --root="$T" --dbpath=/usr/share/rpm -e --justdb --nodeps --noscripts \
  kernel kernel-core kernel-modules kernel-modules-core kernel-modules-extra
rpm --root="$T" --dbpath=/usr/share/rpm -i --justdb --nodeps --noscripts --ignorearch "$RPM"
rpm --root="$T" --dbpath=/usr/share/rpm -q kernel-acer-a14-11m
! rpm --root="$T" --dbpath=/usr/share/rpm -q kernel-core >/dev/null
rm -rf "$T/usr/share/rpm/__db"* "$T/usr/share/rpm/.rpm.lock" 2>/dev/null || true

# 3. module dependencies
depmod -b "$T/usr" "$K"
test -s "$T/usr/lib/modules/$K/modules.dep"

# 4. initramfs: the generic one with the new kernel's modules
I=$D/initramfs; rm -rf "$I"; mkdir "$I"
(cd "$I" && zstd -dc "$D/generic-initramfs.img" | cpio -idm --quiet)
old=$I/usr/lib/modules/$OLDK; new=$I/usr/lib/modules/$K
python3 - "$old" "$T/usr/lib/modules/$K" "$new" <<'PY'
import os, shutil, sys
old, src, new = sys.argv[1:]
base = lambda p: p.split('.ko')[0]
avail = {}
for dp, _d, fs in os.walk(src):
    for f in fs:
        if '.ko' in f:
            rel = os.path.relpath(os.path.join(dp, f), src)
            avail[base(os.path.basename(rel)).replace('-', '_')] = rel
builtin = {base(os.path.basename(l.strip())).replace('-', '_') for l in open(os.path.join(src, 'modules.builtin'))}
dep = {}
for l in open(os.path.join(src, 'modules.dep')):
    k, _, v = l.partition(':')
    dep[k.strip()] = v.split()
want, missing = set(), []
for dp, _d, fs in os.walk(old):
    for f in fs:
        if '.ko' not in f:
            continue
        name = base(f).replace('-', '_')
        if name in avail:
            want.add(avail[name])
        elif name not in builtin:
            missing.append(name)
todo = list(want)
while todo:
    for d in dep.get(todo.pop(), []):
        if d not in want:
            want.add(d); todo.append(d)
for rel in sorted(want):
    os.makedirs(os.path.dirname(os.path.join(new, rel)), exist_ok=True)
    shutil.copy2(os.path.join(src, rel), os.path.join(new, rel))
for f in ('modules.order', 'modules.builtin', 'modules.builtin.modinfo'):
    shutil.copy2(os.path.join(src, f), os.path.join(new, f))
print(f'initramfs modules: {len(want)} (generic had them or needs them); '
      f'not in the new kernel: {len(missing)}: {" ".join(sorted(missing))}')
PY
rm -rf "$old"
depmod -b "$I/usr" "$K"
(cd "$I" && find . -mindepth 1 | LC_ALL=C sort | cpio -o -H newc --quiet -R 0:0 | zstd -q -15 -T16) > "$T/usr/lib/modules/$K/initramfs.img"
chmod 0644 "$T/usr/lib/modules/$K/initramfs.img"
# Boot path drivers: a module in the initramfs, or built in (bool options such
# as PCIE_QCOM are not listed in modules.builtin, so the config decides).
for mc in nvme:BLK_DEV_NVME pcie-qcom:PCIE_QCOM phy-qcom-qmp-pcie:PHY_QCOM_QMP_PCIE msm:DRM_MSM i2c-hid-of:I2C_HID_OF; do
  m=${mc%%:*} c=${mc#*:}
  find "$new" -name "${m}.ko*" | grep -q . || find "$new" -name "$(echo $m | tr - _).ko*" | grep -q . || \
    grep -qx "CONFIG_$c=y" "$T/usr/lib/modules/$K/config" || { echo "initramfs lacks $m" >&2; exit 1; }
done
rm -rf "$I"
ls -la "$T/usr/lib/modules/$K/"

# 5. commit + delta (no default ACLs from /srv/dev-storage in the tree)
setfacl -R -b -k "$T"
ostree --repo="$P" init --mode=archive
ostree --repo="$P" pull-local "$R" "$C"
V=$(ostree --repo="$P" show "$C" | sed -n 's/^Version: //p')
meta=()
for key in build-id build-version channel display-name; do
  val=$(ostree --repo="$P" show --print-metadata-key="org.projectluma.$key" "$C" 2>/dev/null | sed "s/^'//; s/'$//") || continue
  [ -n "$val" ] && meta+=("--add-metadata-string=org.projectluma.$key=$val")
done
N=$(ostree --repo="$P" commit --branch="$REF" --tree=dir="$T" --parent="$C" \
  --selinux-policy="$T" --bootable --no-bindings \
  --subject="Acer Aspire 14 AI (A14-11M): $V with $K" \
  --add-metadata-string=version="$V.a14-11m" \
  --add-metadata-string=org.projectluma.architecture=aarch64 \
  --add-metadata-string=org.projectluma.hardware-target=acer,aspire-a14-11m \
  --add-metadata-string=org.projectluma.base-commit="$C" "${meta[@]}")
echo "$N" > "$D/DERIVED-COMMIT"; echo "$C" > "$D/BASE-COMMIT"; echo "$K" > "$D/KERNEL-RELEASE"
ostree --repo="$P" static-delta generate --min-fallback-size=4096 --from="$C" --to="$N" --inline --filename="$D/a14-11m.delta"
ostree --repo="$P" diff "$C" "$N" | awk '{print $2}' | cut -d/ -f1-4 | sort | uniq -c | sort -rn | head -12
date -u +"derive: done %FT%TZ commit $N"
