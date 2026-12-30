#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Runs inside the VM of run.sh: the whole installation over emulated USB, from
# the command line and from Chromium over WebUSB, undisturbed and disturbed.
#
#   usb.sh BIN SITE [native|browser|permission|all]
#
# BIN   directory with luma-phone-install (testing), luma-phone-publish and
#       luma-pretend-usb
# SITE  directory with the test page and release/ (tests/demo-release.sh)
set -u
bin=$1 site=$2 which=${3:-all}
key=$(cat "$site/release/test-key.pub")
export XDG_STATE_HOME=/run/state
"$bin/luma-phone-publish" serve "$site" 8000 2>/dev/null &
mkdir -p /etc/chromium/policies/managed
echo '{"WebUsbAllowDevicesForUrls":[{"devices":[{"vendor_id":6353,"product_id":20192}],"urls":["http://localhost:8000"]}]}' > /etc/chromium/policies/managed/usb.json
failed=0 serial=PRETEND0001

unplug() {
  kill "$phone" 2>/dev/null; wait "$phone" 2>/dev/null
  for g in /sys/kernel/config/usb_gadget/*; do
    [ -d "$g" ] || continue
    echo > "$g/UDC" 2>/dev/null
    n=$(basename "$g"); rm "$g"/configs/c.1/ffs.*; umount "/run/$n"
    rmdir "$g"/configs/c.1 "$g"/functions/* "$g"/strings/* "$g"
  done
}

# name, how, phone, troubles, expected (installed or a problem)
try() {
  local name=$1 how=$2 kind=$3 trouble=$4 want=$5 start=$EPOCHREALTIME out=/run/out log=/run/phone.log
  rm -rf /run/state /run/chromium
  if [ "$how" != page ]; then
    "$bin/luma-pretend-usb" dummy_udc.0 "$kind" "$trouble" 512 $serial 2> $log & phone=$!
  fi
  case $how in
    native) timeout 200 "$bin/luma-phone-install" --json --yes --drafts --test-key "$key" --catalogue http://localhost:8000/release/catalog.json > $out 2>&1 < /dev/null ;;
    *) local q="run=1&yes=1&phone=$([ $how = page ] && echo "$kind" || echo usb)&trouble=$(printf %s "$trouble" | sed 's/ /%20/g; s/#/%23/g')"
       if [ "$how" = chosen ]; then
         mkdir -p /run/chromium/Default
         echo '{"profile":{"content_settings":{"exceptions":{"usb_chooser_data":{"http://localhost:8000,*":{"setting":{"chosen-objects":[{"name":"Android","vendor-id":6353,"product-id":20192,"serial-number":"PRETEND0001"}]}}}}}}}' > /run/chromium/Default/Preferences
       fi
       timeout 200 chromium-browser --headless=new --no-sandbox --disable-gpu --enable-logging=stderr --user-data-dir=/run/chromium --remote-debugging-port=0 \
         "http://localhost:8000/?$q" > $out 2>&1 & local c=$!
       for _ in $(seq $([ -n "$want" ] && echo 190 || echo 20)); do grep -q 'done in' $out && break; sleep 1; done
       kill $c; wait $c 2>/dev/null ;;
  esac
  local got; got=$(grep -a -o 'outcome.*' $out | sed -n 's/.*"result":"installed".*/installed/p; s/.*"problem":"\([a-z_]*\)".*/\1/p' | head -1)
  local digest=ok
  if [ "$want" = installed ] && [ "$how" != page ]; then
    sleep 7
    grep -q "installed: $(sed -n 's/^  "sha256": "\(.*\)",/\1/p' "$site/release/luma-aarch64.chunks.json")" $log || digest="WRONG DIGEST"
  fi
  if [ "$got" = "$want" ] && [ "$digest" = ok ]; then echo "ok    $name: $got ($(awk "BEGIN{printf \"%.0f\", $EPOCHREALTIME-$start}") s)"
  else echo "FAIL  $name: '$got' instead of '$want', $digest"; failed=1; grep -a -v ERROR:dbus $out | tail -12; tail -40 $log; fi
  [ "$how" = page ] || unplug
}

if [ "$which" = native ] || [ "$which" = all ]; then
  try "terminal, Pixel 9"                      native pixel-9 "" installed
  try "terminal, cable out in the image"       native pixel-9 "cable@data:120000000" installed
  try "terminal, power lost in the image"      native pixel-9 "power@oem luma-write#3" installed
  try "terminal, restart in the first start"   native pixel-9 "restart@getvar:luma-first-start#2" installed
  try "terminal, silent once"                  native pixel-9 "silent@getvar:unlocked" installed
  try "terminal, damaged piece"                native pixel-9 "damage@data:100000000" installed
  try "terminal, carrier-locked"               native pixel-9 "locked-by-carrier" cant_unlock
  try "terminal, asks about the battery" native pixel-9 "says-no-battery" installed
  try "terminal, unknown bootloader"           native pixel-9 "old-bootloader" bootloader_version
  try "terminal, unknown phone"                native pixel-9-pro "" unknown_phone
  try "terminal, Titan 2 Elite (draft)"        native titan-2-elite "" installed
  try "terminal, Fairphone 6 (draft)"          native fairphone-6 "" installed
fi
if [ "$which" = browser ] || [ "$which" = all ]; then
  try "browser over USB, Pixel 9"              usb pixel-9 "" installed
  try "browser over USB, cable out"            usb pixel-9 "cable@data:120000000" installed
  try "browser over USB, power lost"           usb pixel-9 "power@oem luma-write#3" installed
  try "browser over USB, restart in the first start" usb pixel-9 "restart@getvar:luma-first-start#2" installed
  try "browser over USB, silent once"          usb pixel-9 "silent@getvar:unlocked" installed
  try "browser over USB, damaged piece"        usb pixel-9 "damage@data:100000000" installed
  try "browser over USB, unknown bootloader" usb pixel-9 "old-bootloader" bootloader_version
  try "browser over USB, wrong Android"        usb pixel-9 "unlocked,old-android" android_version
  try "browser, phone inside the page"         page pixel-9 "" installed
  try "browser, inside the page, low battery"  page pixel-9 "unlocked,low-battery" battery_low
fi
if [ "$which" = permission ] || [ "$which" = all ]; then
  # Without the policy, but with what Chromium stores when a person has chosen
  # the phone once: vendor, product and serial number. It must last although the
  # phone leaves the bus several times, and must not cover another phone.
  rm -f /etc/chromium/policies/managed/usb.json
  try "browser, chosen once, Pixel 9"          chosen pixel-9 "" installed
  serial=PRETEND0002
  try "browser, chosen once, another phone"    chosen pixel-9 "" ""
  grep -a -o 'step: [a-z_]*' /run/out | sort -u | tr '\n' ' '; echo
fi
exit $failed
