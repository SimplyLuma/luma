#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Mesa's precompiled shaders (panfrost, asahi) and CLC need host compilers from the same Mesa source;
# prebuilts/mesa-tools lags behind external/mesa3d (its panfrost_compile has no arch 14). Build
# mesa_clc, vtn_bindgen2, panfrost_compile and asahi_clc natively from the tree, once per Mesa
# revision, and link them into /usr/local/bin, which the Android Mesa meson build searches before the
# prebuilts. Usage: mesa-host-tools.sh <mesa source> <cache dir>
set -euo pipefail
src=$1 cache=$2
rev=$(git -C "$src" rev-parse HEAD)-$( (git -C "$src" diff HEAD; git -C "$src" status --porcelain) | sha256sum | cut -c1-12)
tools=(mesa_clc vtn_bindgen2 panfrost_compile asahi_clc)
dest=$cache/$rev
if [ ! -x "$dest/asahi_clc" ]; then
  b=$cache/build
  rm -rf "$b"
  PKG_CONFIG_PATH=/usr/local/lib/pkgconfig:/usr/local/share/pkgconfig PATH=/usr/lib/llvm-18/bin:$PATH \
  meson setup "$b" "$src" --buildtype=release -Dplatforms= -Dgallium-drivers= -Dvulkan-drivers= \
    -Dtools=panfrost,asahi -Dglx=disabled -Degl=disabled -Dgbm=disabled -Dopengl=false -Dgles1=disabled \
    -Dgles2=disabled -Dllvm=enabled -Dmesa-clc=enabled -Dprecomp-compiler=enabled -Dstatic-libclc=all \
    -Dvalgrind=disabled -Dlibunwind=disabled -Dlmsensors=disabled -Dxmlconfig=disabled >"$cache/setup.log" 2>&1 \
    || { tail -30 "$cache/setup.log"; exit 1; }
  targets=()
  for t in "${tools[@]}"; do
    targets+=("$(cd "$b" && ninja -t targets all | sed -n "s|^\(src/[^:]*/$t\): .*|\1|p" | head -1)")
  done
  echo "mesa host tools: ${targets[*]}"
  ninja -j"${JOBS:-12}" -C "$b" "${targets[@]}"
  mkdir -p "$dest.tmp"
  for i in "${!tools[@]}"; do cp "$b/${targets[$i]}" "$dest.tmp/"; done
  rm -rf "$dest" && mv "$dest.tmp" "$dest" && rm -rf "$b"
fi
for t in "${tools[@]}"; do
  if ldd "$dest/$t" | grep -q "not found"; then echo "$t: missing libraries in this image"; ldd "$dest/$t" | grep "not found"; exit 1; fi
  ln -sf "$dest/$t" /usr/local/bin/$t
done
echo "MESA-HOST-TOOLS-OK $rev"
