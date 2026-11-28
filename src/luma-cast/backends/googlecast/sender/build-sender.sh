#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Build luma-cast-googlecast-sender from Open Screen with Fedora's own toolchain
# (clang, lld, llvm-ar, compiler-rt, ninja, python3) on x86_64 or aarch64.
# Only sources are fetched: Open Screen at OPENSCREEN_COMMIT, the git dependencies its
# DEPS pins and gn at DEPS' gn_version, each at its pinned revision; gn is built here (the
# generated-header checks of newer gn reject this tree). DEPS' prebuilt binaries
# (Chromium's clang, gn, ninja, cpython, clang-format) are not downloaded, and Rust is off
# (enable_rust=false: jsoncpp and Open Screen's C++ mDNS parser instead of serde_json and
# simple_dns).
#
# build-sender.sh OPENSCREEN_COMMIT SENDER_SRC WORKSPACE STAGE
#   SENDER_SRC  directory with luma_cast_sender.cc and BUILD.gn.in
#   STAGE       receives sender/{luma-cast-googlecast-sender,licenses/,openscreen-revisions.txt}
# Needs: clang lld llvm compiler-rt ninja-build python3 git glib2-devel (Chromium's //build reads it).
set -euo pipefail
commit=${1:?openscreen commit} sender_src=${2:?sender source} ws=${3:?workspace} stage=${4:?stage}

case "$(uname -m)" in
  x86_64) target_cpu=x64 ;;
  aarch64) target_cpu=arm64 ;;
  *) printf 'error: unsupported architecture %s\n' "$(uname -m)" >&2; exit 1 ;;
esac
clang_major=$(clang -dumpversion | cut -d. -f1)
# Chromium's //build looks for compiler-rt under <arch>-unknown-linux-gnu; Fedora installs it
# under the compiler's own triple. A clang_base_path of links to the system tools and resource
# directory bridges that (//build passes -no-canonical-prefixes, so clang finds its headers
# relative to these links).
llvm="$ws/llvm" resource=$(clang -print-resource-dir)
mkdir -p "$llvm/bin" "$llvm/lib/clang/$clang_major/lib"
for tool in /usr/bin/clang* /usr/bin/llvm-* /usr/bin/ld.lld /usr/bin/lld*; do
  [ -e "$llvm/bin/${tool##*/}" ] || ln -s "$tool" "$llvm/bin/"
done
for entry in "$resource"/* "$resource"/lib/*; do
  link="$llvm/lib/clang/$clang_major/${entry#"$resource"/}"
  [ "$entry" = "$resource/lib" ] || [ -e "$link" ] || ln -s "$entry" "$link"
done
ln -sfn "$(clang --print-runtime-dir)" "$llvm/lib/clang/$clang_major/lib/$(uname -m)-unknown-linux-gnu"

fetch() {  # fetch DIR URL REV: one revision, no history
  mkdir -p "$1"
  git -C "$1" init -q
  git -C "$1" fetch -q --depth 1 "$2" "$3"
  git -C "$1" -c advice.detachedHead=false checkout -q FETCH_HEAD
}
os="$ws/openscreen"
[ -d "$os/.git" ] || fetch "$os" https://chromium.googlesource.com/openscreen "$commit"
cd "$os"
[ "$(git rev-parse HEAD)" = "$commit" ] || { printf 'error: %s is not at %s\n' "$os" "$commit" >&2; exit 1; }

# DEPS: every git dependency except the ones this build never reads.
python3 -I - DEPS > "$ws/deps.txt" <<'PY'
import sys
skip = {'third_party/rust', 'third_party/instrumented_libs', 'third_party/clang-format/script'}
scope = {'Var': lambda name: '{%s}' % name, 'Str': str}
exec(open(sys.argv[1]).read(), scope)
for path, dep in scope['deps'].items():
    if isinstance(dep, str):
        dep = {'url': dep}
    if dep.get('dep_type', 'git') != 'git' or path in skip:
        continue
    url, rev = dep['url'].format(**scope['vars']).rsplit('@', 1)
    print(path, url, rev)
PY
while read -r path url rev; do
  [ "$(git -C "$path" rev-parse -q --verify HEAD 2>/dev/null)" = "$rev" ] || fetch "$path" "$url" "$rev"
done < "$ws/deps.txt"
# gn at the revision DEPS pins, built with the system clang.
gn_rev=$(sed -n "s/^ *'gn_version': 'git_revision:\([0-9a-f]*\)',/\1/p" DEPS)
gn="$ws/gn/out/gn"
if [ ! -x "$gn" ]; then
  fetch "$ws/gn" https://gn.googlesource.com/gn "$gn_rev"
  mkdir -p "$ws/gn/out"
  printf '#ifndef OUT_LAST_COMMIT_POSITION_H_\n#define OUT_LAST_COMMIT_POSITION_H_\n#define LAST_COMMIT_POSITION_NUM 0\n#define LAST_COMMIT_POSITION "%s"\n#endif\n' \
    "${gn_rev:0:12}" > "$ws/gn/out/last_commit_position.h"
  (cd "$ws/gn" && CC=clang CXX=clang++ AR=llvm-ar python3 build/gen.py --no-last-commit-position --no-static-libstdc++ \
    && ninja -C out gn)
fi
# Flags //build passes that only Chromium's newer clang knows. Each one is diagnostics, a
# sanitizer-only __has_feature switch, or turns off an optimisation older clang lacks.
if [ "$clang_major" -lt 24 ]; then
  sed -i -e 's/"-fdiagnostics-show-inlining-chain"//' -e 's/"-fno-lifetime-dse"//' build/config/compiler/BUILD.gn
  sed -i '/"-fsanitize-ignore-for-ubsan-feature=/d' build/config/sanitizers/sanitizers.gni
fi
# What gclient would write from DEPS' gclient_gn_args.
printf '# Generated from DEPS gclient_gn_args.\nbuild_with_chromium = false\n' > build/config/gclient_args.gni
# The one DEPS hook the build reads: protoc_wrapper.py, a source file from Chromium.
[ -f tools/protoc_wrapper/protoc_wrapper.py ] || python3 tools/download-chromium-file.py \
  --revision "$(sed -n "s/^ *'chrome_version': '\(.*\)',/\1/p" DEPS)" \
  --path tools/protoc_wrapper/protoc_wrapper.py --output tools/protoc_wrapper/protoc_wrapper.py

cp "$sender_src/luma_cast_sender.cc" cast/standalone_sender/
grep -q luma-cast-googlecast-sender cast/standalone_sender/BUILD.gn || cat "$sender_src/BUILD.gn.in" >> cast/standalone_sender/BUILD.gn

"$gn" gen out/luma --script-executable=/usr/bin/python3 --args="
  target_cpu=\"$target_cpu\" is_debug=false
  is_clang=true clang_base_path=\"$llvm\" clang_version=\"$clang_major\" clang_use_chrome_plugins=false
  use_sysroot=false enable_rust=false treat_warnings_as_errors=false
  have_ffmpeg=false have_libsdl2=false have_libopus=false have_libvpx=false"
# lld starts a thread per core for every link: keep parallelism modest in containers.
jobs=${SENDER_JOBS:-$(( $(nproc) > 8 ? 8 : $(nproc) ))}
ninja -j"$jobs" -C out/luma cast/standalone_sender:luma-cast-googlecast-sender

mkdir -p "$stage/sender/licenses"
install -m 0755 out/luma/luma-cast-googlecast-sender "$stage/sender/"
cp LICENSE "$stage/sender/licenses/openscreen-LICENSE"
for dep in abseil:src/LICENSE boringssl:src/LICENSE jsoncpp:src/LICENSE modp_b64:LICENSE \
           perfetto:src/LICENSE protobuf:LICENSE; do
  cp "third_party/${dep%%:*}/${dep#*:}" "$stage/sender/licenses/${dep%%:*}-LICENSE"
done
cp third_party/libc++/src/LICENSE.TXT "$stage/sender/licenses/libcxx-LICENSE.TXT"
{
  echo "openscreen $(git rev-parse HEAD)"
  while read -r path url rev; do echo "dep $path $url@$rev"; done < "$ws/deps.txt"
  echo "toolchain $(clang --version | head -n1); gn $("$gn" --version); ninja $(ninja --version)"
} > "$stage/sender/openscreen-revisions.txt"
