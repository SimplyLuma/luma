#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Functional tests for the DBG-USB-SERIAL-01 helper with mocked configfs state.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
helper=$repo_root/src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial
if ! command -v bwrap >/dev/null 2>&1 || ! command -v unshare >/dev/null 2>&1; then
  echo 'SKIP: bwrap or unshare is unavailable'
  exit 77
fi
if ! unshare -Ur true >/dev/null 2>&1; then
  echo 'SKIP: user namespaces are unavailable'
  exit 77
fi

tmp=$(mktemp -d "${TMPDIR:-/tmp}/luma-reatoll-debug-test.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
case_dir=

make_case() {
  local name=$1
  case_dir=$tmp/$name
  mkdir -p \
    "$case_dir/config/usb_gadget/g1/functions/ncm.usb0" \
    "$case_dir/config/usb_gadget/g1/configs/c.1" \
    "$case_dir/udc/a600000.usb" \
    "$case_dir/tty" \
    "$case_dir/work/mockbin"
  printf 'a600000.usb\n' >"$case_dir/config/usb_gadget/g1/UDC"
  ln -s /sys/kernel/config/usb_gadget/g1/functions/ncm.usb0 \
    "$case_dir/config/usb_gadget/g1/configs/c.1/ncm.usb0"
  cp "$helper" "$case_dir/work/helper"
  cp "$tmp/mockbin/"* "$case_dir/work/mockbin/"
}

run_helper() {
  local dir=$1 port_num=$2 log=$3 dev_state=${4:-absent}
  local dev_args=()
  if [ "$dev_state" = present ]; then
    dev_args=(--symlink /dev/null /dev/ttyGS0)
  fi
  set +e
  bwrap --unshare-all --die-with-parent \
    --ro-bind /usr /usr --ro-bind /bin /bin --ro-bind /lib /lib --ro-bind /lib64 /lib64 \
    --dev /dev "${dev_args[@]}" --dir /tmp \
    --dir /sys --dir /sys/kernel --dir /sys/kernel/config \
    --bind "$dir/config" /sys/kernel/config \
    --dir /sys/class --dir /sys/class/udc --bind "$dir/udc" /sys/class/udc \
    --dir /sys/class/tty --bind "$dir/tty" /sys/class/tty \
    --dir /work --bind "$dir/work" /work \
    --setenv MOCK_PORT_NUM "$port_num" \
    --setenv PATH /work/mockbin:/usr/bin:/bin \
    /bin/sh /work/helper >"$log" 2>&1
  local rc=$?
  set -e
  return "$rc"
}

assert_network_restored() {
  local dir=$1
  [ "$(cat "$dir/config/usb_gadget/g1/UDC")" = a600000.usb ]
  [ -L "$dir/config/usb_gadget/g1/configs/c.1/ncm.usb0" ]
}

mkdir -p "$tmp/mockbin"
cat >"$tmp/mockbin/mkdir" <<'EOF'
#!/bin/sh
set -eu
/usr/bin/mkdir "$@"
for last do :; done
case "$last" in
  */functions/acm.GS0) printf '%s\n' "$MOCK_PORT_NUM" >"$last/port_num" ;;
esac
EOF
cat >"$tmp/mockbin/rmdir" <<'EOF'
#!/bin/sh
set -eu
for last do :; done
case "$last" in
  */functions/acm.GS0) /usr/bin/rm -f "$last/port_num" ;;
esac
exec /usr/bin/rmdir "$@"
EOF
cat >"$tmp/mockbin/sleep" <<'EOF'
#!/bin/sh
set -eu
: >/sys/class/tty/ttyGS0
if [ ! -e /dev/ttyGS0 ]; then
  /usr/bin/ln -s /dev/null /dev/ttyGS0
fi
/bin/sleep 0.01
EOF
chmod 0755 "$tmp/mockbin/"*

make_case success
if ! run_helper "$case_dir" 0 "$case_dir/first.log"; then
  cat "$case_dir/first.log" >&2
  exit 1
fi
grep -F 'ready: /dev/ttyGS0 with ncm.usb0 on a600000.usb' "$case_dir/first.log"
assert_network_restored "$case_dir"
[ -L "$case_dir/config/usb_gadget/g1/configs/c.1/acm.GS0" ]
[ "$(cat "$case_dir/config/usb_gadget/g1/functions/acm.GS0/port_num")" = 0 ]
[ -e "$case_dir/tty/ttyGS0" ]
if ! run_helper "$case_dir" 0 "$case_dir/second.log" present; then
  cat "$case_dir/second.log" >&2
  exit 1
fi
grep -F 'already active: /dev/ttyGS0 with ncm.usb0 on a600000.usb' "$case_dir/second.log"
assert_network_restored "$case_dir"
echo 'PASS: success and idempotent rerun preserve NCM, UDC and ttyGS0'

make_case wrong-port
if run_helper "$case_dir" 1 "$case_dir/log"; then
  echo 'wrong port_num unexpectedly succeeded' >&2
  exit 1
fi
grep -F 'acm.GS0 allocated ttyGS1 instead of ttyGS0' "$case_dir/log"
assert_network_restored "$case_dir"
[ ! -e "$case_dir/config/usb_gadget/g1/functions/acm.GS0" ]
[ ! -L "$case_dir/config/usb_gadget/g1/configs/c.1/acm.GS0" ]
[ ! -e "$case_dir/tty/ttyGS0" ]
if grep -F 'CRITICAL' "$case_dir/log"; then
  echo 'wrong-port rollback reported a critical failure' >&2
  exit 1
fi
echo 'PASS: wrong port_num rolls back ACM and restores NCM/UDC'

make_case preexisting
: >"$case_dir/tty/ttyGS0"
if run_helper "$case_dir" 0 "$case_dir/log" present; then
  echo 'pre-existing ttyGS0 unexpectedly succeeded' >&2
  exit 1
fi
grep -F 'ttyGS0 is already allocated by another function' "$case_dir/log"
assert_network_restored "$case_dir"
[ ! -e "$case_dir/config/usb_gadget/g1/functions/acm.GS0" ]
[ ! -L "$case_dir/config/usb_gadget/g1/configs/c.1/acm.GS0" ]
echo 'PASS: pre-existing ttyGS0 is refused before gadget reconfiguration'
