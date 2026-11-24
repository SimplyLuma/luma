#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Fetch the pinned AOSP storageproxyd, libtrusty and Trusty storage interface
# sources (Apache-2.0) into ./upstream. Nothing here is copied into the tree.
set -eu
out=${1:-upstream}
core=e9d1fa3705d7fbd0ac1c942bc4c276161bfbfed1   # platform/system/core android16-qpr2-release
tlib=f592a4e96a85b1912537df3674524a897bd29a64   # trusty/lib
mkdir -p "$out/include/trusty" "$out/include/interface/storage"
get() { curl -sfL "https://android.googlesource.com/$1/+/$2/$3?format=TEXT" | base64 -d > "$4"; }
for f in ipc.c ipc.h log.h proxy.c rpmb.c rpmb.h storage.c storage.h checkpoint_handling.h watchdog.h; do
  get platform/system/core $core trusty/storage/proxy/$f "$out/$f"
done
get platform/system/core $core trusty/libtrusty/trusty.c "$out/trusty.c"
get platform/system/core $core trusty/libtrusty/include/trusty/tipc.h "$out/include/trusty/tipc.h"
get platform/system/core $core trusty/libtrusty/include/trusty/ipc.h "$out/include/trusty/ipc.h"
get trusty/lib $tlib interface/storage/include/interface/storage/storage.h "$out/include/interface/storage/storage.h"
(cd "$out" && sha256sum -c ../upstream.sha256)
