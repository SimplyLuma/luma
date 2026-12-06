#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Configure a prepared A16 tree: the A16 7.3.6 configuration plus Luma's
# fragment, then require the A16 settings and Luma's security/boot settings.
# usage: configure-zenbook-a16.sh SOURCE OUTPUT A16_CHECKOUT
set -euo pipefail
repo_root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
source_dir=$(realpath "${1:?usage: configure-zenbook-a16.sh SOURCE OUTPUT A16_CHECKOUT}")
output_dir=$(realpath -m "${2:?}")
a16=$(realpath "${3:?}")
lock=$repo_root/config/kernel/zenbook-a16-7.3.json
mkdir -p "$output_dir"
export ARCH=arm64
if [ -z "${CROSS_COMPILE+x}" ]; then
  CROSS_COMPILE=
  [ "$(uname -m)" = aarch64 ] || CROSS_COMPILE=aarch64-linux-gnu-
fi
export CROSS_COMPILE
"$source_dir/scripts/kconfig/merge_config.sh" -m -O "$output_dir" \
  "$a16/kernel/stable/config" "$repo_root/config/kernel/zenbook-a16.config"
make -C "$source_dir" O="$output_dir" olddefconfig
# kernelrelease reads include/config/auto.conf, which olddefconfig leaves stale
# in a reused build tree; syncconfig regenerates it from the new .config.
make -C "$source_dir" O="$output_dir" syncconfig
python3 - "$output_dir/.config" "$a16/kernel/stable/required.config" <<'PY'
import pathlib,sys
text=set(pathlib.Path(sys.argv[1]).read_text().splitlines())
required=[l for l in pathlib.Path(sys.argv[2]).read_text().splitlines() if l.startswith('CONFIG_')]
# Luma turns the PMIC GLINK RTC off (config/kernel/zenbook-a16.config explains why).
required=[r for r in required if r!='CONFIG_RTC_DRV_QCOM_GLINK=m']
required+=['CONFIG_ARM64_4K_PAGES=y','CONFIG_ARCH_QCOM=y','CONFIG_SECURITY_SELINUX=y',
           'CONFIG_LSM="lockdown,yama,integrity,selinux,bpf,landlock,ipe"','CONFIG_BPF_LSM=y',
           'CONFIG_DEBUG_INFO_BTF=y','CONFIG_MODULE_SIG=y','CONFIG_MODULE_SIG_ALL=y',
           'CONFIG_EFI_STUB=y','CONFIG_EROFS_FS=y','CONFIG_OVERLAY_FS=y','CONFIG_SQUASHFS=y',
           'CONFIG_CLK_GLYMUR_GCC=y','CONFIG_PINCTRL_GLYMUR=y','CONFIG_INTERCONNECT_QCOM_GLYMUR=y',
           'CONFIG_VIRTIO_BLK=y','CONFIG_VIRTIO_PCI=y']
missing=[r for r in required if r not in text]
if missing: raise SystemExit('Required configuration lost: '+', '.join(missing))
PY
release=$(make -s -C "$source_dir" O="$output_dir" kernelrelease)
expected=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["release"])' "$lock")
[ "$release" = "$expected" ] || { printf 'kernel release differs: %s != %s\n' "$release" "$expected" >&2; exit 1; }
printf 'Configured %s\n' "$release"
