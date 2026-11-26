#!/bin/bash
# Runs as root inside a test VM (stdin of `vm.sh ssh`), after prepare-vm.sh.
#   image-overlay.sh preview-off   the person's user-level preview goes; the image's own package answers again
#   image-overlay.sh install       and /root/lcs.tgz (src/luma-connect-sync) goes where the package puts it, in an
#                                  /usr overlay a reboot drops (ostree admin unlock): the packaged unit, /usr/bin and
#                                  site-packages, so the service runs exactly as an installed one does
# Prints JSON lines.
set -euo pipefail
mode=${1:?preview-off or install}
u=luma-sync; home=/home/$u; uid=$(id -u $u)
rm -f "$home/.config/systemd/user/luma-connect-syncd.service" "$home/.local/share/dbus-1/services/org.projectluma.ConnectSync1.service" \
  "$home/.local/bin/luma-sync"
rm -rf "$home/.local/lib/luma-connect-sync"
if [ "$mode" = install ]; then
  [ -w /usr/bin ] || ostree admin unlock >/dev/null
  site=$(python3 -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
  src=$(mktemp -d); tar -xzf /root/lcs.tgz -C "$src"
  rm -rf "$site/luma_connect_sync"
  install -d "$site/luma_connect_sync/apps_api"
  install -m 0644 "$src"/luma_connect_sync/*.py "$src/luma_connect_sync/bip39-english.txt" "$site/luma_connect_sync/"
  install -m 0644 "$src"/luma_connect_sync/apps_api/*.py "$site/luma_connect_sync/apps_api/"
  install -m 0755 "$src/bin/luma-sync" "$src/bin/luma-connect-syncd" /usr/bin/
  install -m 0644 "$src/data/luma-connect-syncd.service" /usr/lib/systemd/user/luma-connect-syncd.service
  python3 -m compileall -q "$site/luma_connect_sync"
  restorecon -RF "$site/luma_connect_sync" /usr/bin/luma-sync /usr/bin/luma-connect-syncd /usr/lib/systemd/user/luma-connect-syncd.service
  rm -rf "$src"
fi
env="XDG_RUNTIME_DIR=/run/user/$uid DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus"
runuser -u $u -- env $env systemctl --user daemon-reload
runuser -u $u -- env $env systemctl --user restart luma-connect-syncd
sleep 2
unit=$(runuser -u $u -- env $env systemctl --user show -p FragmentPath --value luma-connect-syncd)
pid=$(runuser -u $u -- env $env systemctl --user show -p MainPID --value luma-connect-syncd)
module=$(runuser -u $u -- env $env python3 -c 'import luma_connect_sync, os; print(os.path.dirname(luma_connect_sync.__file__))')
callers=$( [ -f "$module/callers.py" ] && sha256sum "$module/callers.py" | cut -c1-12 || echo none)
echo "{\"check\": \"$mode\", \"unit\": \"$unit\", \"pid\": \"$pid\", \"module\": \"$module\", \"callers_py\": \"$callers\", \"rpm\": \"$(rpm -q luma-connect-sync)\"}"
