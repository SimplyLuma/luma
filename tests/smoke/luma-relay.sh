#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

failures=0
check() {
  description=$1
  shift
  if "$@"; then
    printf 'PASS  %s\n' "$description"
  else
    printf 'FAIL  %s\n' "$description"
    failures=$((failures + 1))
  fi
}

check 'Luma Relay package' rpm -q luma-relay
if [ "$(uname -m)" = aarch64 ]; then
  check 'Wine for ARM' rpm -q luma-wine fex-emu-wine
  check 'Relay sandbox is packaged' rpm -q bubblewrap
  check 'x86 programs can be translated' bash -c \
    'luma-relay doctor | python3 -c "import json,sys; assert json.load(sys.stdin)[\"translated_windows_processors\"] == [\"x86_64\", \"x86\"]"'
  check 'prepared Windows environment' test -s /usr/share/luma-relay/windows-template/system.reg
  check 'its short inf' test -s /usr/share/luma-relay/windows-template/.luma-wine.inf
  check 'Wine WoW64 PE files may be relocated (#611)' bash -c \
    'for f in /usr/lib64/wine-wow64/wine/i386-windows/ntdll.dll /usr/lib64/wine-wow64/wine/aarch64-unix/ntdll.so; do
       stat -c %C "$f" | grep -q ":textrel_shlib_t:" || exit 1
     done'
  exit "$failures"
fi
check 'Relay Wine Explorer integration' \
  rpm -q wine-luma-relay-explorer-11.0-3.luma.2.fc44.x86_64
check 'Wine 11 runtime' bash -c 'wine --version | grep -Eq "wine-1[1-9]"'
check 'Wine Mono is the release of the Wine project' bash -c \
  'rpm -q wine-mono | grep -Fq .luma. &&
   ! grep -qa libgcc_s_dw2 /usr/share/wine/mono/wine-mono-*/bin/libmono-2.0-x86.dll'
check 'Wine Gecko x86 is packaged' rpm -q mingw32-wine-gecko
check 'Wine Gecko x86_64 is packaged' rpm -q mingw64-wine-gecko
check 'DXVK is packaged' rpm -q wine-dxvk
check 'Relay sandbox is packaged' rpm -q bubblewrap
check 'Relay diagnostics pass' bash -c \
  'luma-relay doctor | grep -q '"'"'"wine_available": true'"'"''
check 'EXE handler is Relay' bash -c \
  'test "$(xdg-mime query default application/vnd.microsoft.portable-executable)" = org.projectluma.RelayInstaller.desktop'
check 'MSI handler is Relay' bash -c \
  'test "$(xdg-mime query default application/x-msi)" = org.projectluma.RelayInstaller.desktop'
check 'No idle Relay daemon is installed' bash -c \
  '! systemctl --user list-unit-files | grep -q luma-relay.service'
check 'Relay Wine override is source-owned and scoped' bash -c \
  'test -x /usr/libexec/luma-relay/wine/x86_64-windows/explorer.exe && \
   test -x /usr/lib64/wine-wow64/wine/x86_64-windows/luma_relay.dll && \
   test -x /usr/lib64/wine-wow64/wine/i386-windows/luma_relay.dll && \
   test -x /usr/lib64/wine-wow64/wine/x86_64-unix/luma_relay.so && \
   strings /usr/libexec/luma-relay/wine/x86_64-windows/explorer.exe | \
     grep -q LUMA_RELAY_NOTIFY_SOCKET'
check 'Wine WoW64 PE files may be relocated (#611)' bash -c \
  'for f in /usr/lib64/wine-wow64/wine/i386-windows/ntdll.dll /usr/lib64/wine-wow64/wine/x86_64-unix/ntdll.so; do
     stat -c %C "$f" | grep -q ":textrel_shlib_t:" || exit 1
   done'

exit "$failures"
