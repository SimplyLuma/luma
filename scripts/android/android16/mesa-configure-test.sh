#!/bin/bash
# Configure-only test of the Android Mesa meson build (no compile), in a scratch dir. Needs /logs/mesa-meson.sh: the meson line from a failed build log. Run in the builder image with /src ro and /scratch.
set -e
ln -sf /src/prebuilts/clang/host/linux-x86/clang-r563880c/bin/ld.lld /usr/local/bin/ld.lld
rm -rf /scratch/mesa && mkdir -p /scratch/mesa && cp -r /src/external/mesa3d/. /scratch/mesa/
cd /scratch/mesa
mkdir -p subprojects/llvm && printf "project('llvm', 'cpp', version : '22.0.0')\ndep_llvm = declare_dependency()\nhas_rtti = false\n" > subprojects/llvm/meson.build
opts=$(grep -oE -- "--cross-file.*-Dprecomp-compiler=system" /logs/mesa-meson.sh)
export PATH=/src/prebuilts/build-tools/path/linux-x86:/src/prebuilts/mesa-tools/root/bin:$PATH
cd /src && eval PATH=/usr/bin:/usr/local/bin:\$PATH meson setup /scratch/mesa/build /scratch/mesa $opts 2>&1 | tail -40
