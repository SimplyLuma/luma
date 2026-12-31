#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# DBG-USB-SERIAL-01 early-boot hook. Add ACM to the already-running NCM
# gadget, then answer at most one optional ping during a two-second window.
# This is not a debug shell and the boot always continues unattended, including
# when optional debug setup fails; helper rollback status is logged separately.
set -eu

helper=/usr/libexec/luma-reatoll-debug-usb-serial
if [ ! -x "$helper" ]; then
  printf '%s\n' 'DBG-USB-SERIAL-01: ERROR: registered helper is missing; continuing boot' >&2
  exit 0
fi
if ! "$helper"; then
  printf '%s\n' 'DBG-USB-SERIAL-01: ERROR: helper failed; continuing boot without assuming USB rollback succeeded' >&2
  exit 0
fi

if ! command -v timeout >/dev/null 2>&1; then
  printf '%s\n' 'DBG-USB-SERIAL-01: ERROR: timeout is unavailable; continuing boot without the early handshake' >&2
  exit 0
fi
if timeout 2 sh -c 'IFS= read -r line < /dev/ttyGS0 && printf "DBG-USB-SERIAL-01-EARLY-OK:%s\n" "$line" > /dev/ttyGS0'; then
  printf '%s\n' 'DBG-USB-SERIAL-01: early input answered' >&2
else
  rc=$?
  printf 'DBG-USB-SERIAL-01: no early input (status %s); continuing boot\n' "$rc" >&2
fi
exit 0
