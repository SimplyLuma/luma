#!/bin/bash
# The switch and the way back to the usual session, in a folder instead of a system.
set -eu; cd "$(dirname "$0")/.."; T=$(mktemp -d); trap 'rm -rf "${T:?}"' EXIT; export LUMA_HOLD_ROOT=$T; U=$(id -nu); A=$T/var/lib/AccountsService/users/$U
mkdir -p "$T/usr/share/luma/hold" "$(dirname "$A")"; cp pkg/luma-hold.desktop "$T/usr/share/luma/hold/"; printf '[User]\nSession=gnome\nIcon=/x\n' > "$A"; cp "$A" "$T/was"
is() { [ "$1" = "$2" ] || { echo "expected '$2', got '$1'"; exit 1; }; }
unset XDG_RUNTIME_DIR; export HOME=$T/home; h() { bash pkg/luma-hold "$@"; }
is "$(h status)" off; h on >/dev/null; is "$(h status)" on; grep -qx Session=luma-hold "$A"; h on >/dev/null; h off >/dev/null; is "$(h status)" off; is "$(sort "$A")" "$(sort "$T/was")"; [ ! -e "$T/usr/local/share/wayland-sessions/luma-hold.desktop" ]
# somebody chose another session meanwhile: off does not touch that
h on >/dev/null; sed -i 's/^Session=.*/Session=other/' "$A"; h off >/dev/null; grep -qx Session=other "$A"
# the session program
L=$T/lib; mkdir -p "$L"; printf '#!/bin/sh\necho usual\n' > "$T/usual"; printf '#!/bin/sh\nexit 0\n' > "$L/luma-hold"; chmod +x "$T/usual" "$L/luma-hold"; export LUMA_SWAP_LIB=$L LUMA_USUAL_SESSION=$T/usual; s() { bash pkg/luma-hold-session 2>/dev/null; }
is "$(s)" usual                                                             # not installed
printf '#!/bin/sh\necho error no\n' > "$L/swapd"; chmod +x "$L/swapd"; is "$(s | tail -1)" usual; is "$(s | tail -1)" usual  # does not start
printf '#!/bin/sh\necho ok\n' > "$L/swapd"; is "$(s)" usual                  # twice: not tried again
rm "$HOME/.local/state/luma-hold-failed"; is "$(s)" ok                       # works
echo "switch: good"
