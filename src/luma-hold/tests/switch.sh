#!/bin/bash
# The switch and the way back to the usual session, in a folder instead of a system.
set -eu; cd "$(dirname "$0")/.."; T=$(mktemp -d); trap 'rm -rf "${T:?}"' EXIT; export LUMA_HOLD_ROOT=$T; U=$(id -nu); A=$T/var/lib/AccountsService/users/$U
mkdir -p "$T/usr/share/luma/hold" "$(dirname "$A")"; cp pkg/luma-hold.desktop "$T/usr/share/luma/hold/"; printf '[User]\nSession=gnome\nIcon=/x\n' > "$A"; cp "$A" "$T/was"
is() { [ "$1" = "$2" ] || { echo "expected '$2', got '$1'"; exit 1; }; }
unset XDG_RUNTIME_DIR; export HOME=$T/home; h() { bash pkg/luma-hold "$@"; }
is "$(h status)" off; h on >/dev/null; is "$(h status)" on; grep -qx Session=luma-hold "$A"; h on >/dev/null; h off >/dev/null; is "$(h status)" off; is "$(sort "$A")" "$(sort "$T/was")"; [ ! -e "$T/usr/local/share/wayland-sessions/luma-hold.desktop" ]
# somebody chose another session meanwhile: off does not touch that
h on >/dev/null; sed -i 's/^Session=.*/Session=other/' "$A"; h off >/dev/null; grep -qx Session=other "$A"
# Mods says it in one word
h on "$(id -u):kde" >/dev/null; is "$(cat "$T/var/lib/luma-hold/$(id -u).desktop")" kde; if h on "$(id -u):../x" >/dev/null; then exit 1; fi; h off >/dev/null
# the session program
C=$T/usr/share/luma/desktops; for d in prairie kde; do mkdir -p "$C/$d"; echo "compositor $T/bin/$d" > "$C/$d/conf"; done; mkdir -p "$T/bin"; printf '#!/bin/sh\n' > "$T/bin/prairie"; chmod +x "$T/bin/prairie"
L=$T/lib; mkdir -p "$L"; printf '#!/bin/sh\necho usual\n' > "$T/usual"; printf '#!/bin/sh\nexit 0\n' > "$L/luma-hold"; chmod +x "$T/usual" "$L/luma-hold"; export LUMA_SWAP_LIB=$L LUMA_USUAL_SESSION=$T/usual; s() { bash pkg/luma-hold-session 2>/dev/null; }
is "$(s)" usual                                                             # not installed
printf '#!/bin/sh\necho error no\n' > "$L/swapd"; chmod +x "$L/swapd"; is "$(s)" usual; [ ! -e "$HOME/.local/state/luma-hold-failed" ] # no other desktop here: nothing is tried
cp "$T/bin/prairie" "$T/bin/kde"; is "$(s | tail -1)" usual; is "$(s | tail -1)" usual  # does not start
printf '#!/bin/sh\necho ok\n' > "$L/swapd"; is "$(s)" usual                  # twice: not tried again
sleep 0.05; h on "$(id -u):kde" >/dev/null; is "$(s)" ok; [ ! -e "$HOME/.local/state/luma-hold-failed" ] # chosen again in Mods: tried again, and works
is "$(s)" ok                       # works
printf '#!/bin/sh\necho "error someone is signed in"\n' > "$L/swapd"; is "$(s | tail -1)" usual; is "$(s | tail -1)" usual; is "$(s | tail -1)" usual; [ "$(wc -l < "$HOME/.local/state/luma-hold-failed")" = 0 ]; [ ! -e "$HOME/.local/state/luma-hold-failed.other" ] # beside another person: no fault, not counted
printf '#!/bin/sh\necho "$2" >> "%s"\n[ "$2" = prairie ] && echo ok || echo error\n' "$T/tried" > "$L/swapd"; echo kde > "$T/var/lib/luma-hold/$(id -u).desktop"
is "$(s | tail -1)" ok; is "$(tr '\n' ' ' < "$T/tried")" "kde prairie "       # the one used last, then Prairie, both on the hold
# apps get what the login shell sets and the person's region, not what belongs to the sign-in's own program
mkdir -p "$T/etc" "$T/fake"; command -v bash > "$T/etc/shells"; printf 'export PATH="$HOME/.local/bin:$PATH" MINE="two words" NOTEXT=1\n' > "$HOME/.bash_profile"
printf '#!/bin/sh\necho "\x27de_DE.UTF-8\x27"\n' > "$T/fake/gsettings"; printf '#!/bin/bash\n[ "$2" = import-environment ] || exit 0; shift 2; case " $* " in *" NOTEXT "*) exit 1 ;; esac; for v; do echo "$v=${!v}"; done >> "%s"\n' "$T/told" > "$T/fake/systemctl"; chmod +x "$T"/fake/*
is "$(SHELL=$(command -v bash) PATH=$T/fake:$PATH XDG_SEAT=seat0 GDMSESSION=x LUMA_SYSTEMCTL=$T/fake/systemctl bash pkg/luma-hold-session 2>/dev/null | tail -1)" ok
grep -qx "MINE=two words" "$T/told" # although the manager refuses one of the others
grep -q "^PATH=$HOME/.local/bin:" "$T/told"; grep -qx "LC_TIME=de_DE.UTF-8" "$T/told"; if grep -E '^(XDG_SEAT|GDMSESSION|SHLVL|LUMA_[A-Z_]*)=' "$T/told"; then exit 1; fi
# services that don't answer at all are asked once, not for every name
printf '#!/bin/sh\necho x >> "%s"\nexec sleep 9\n' "$T/asked" > "$T/fake/systemctl"; is "$(SHELL=$(command -v bash) PATH=$T/fake:$PATH LUMA_SYSTEMCTL=$T/fake/systemctl bash pkg/luma-hold-session 2>/dev/null | tail -1)" ok; is "$(wc -l < "$T/asked" | tr -d ' ')" 1
# a GNOME Shell and the apps it opens have the menus and the input method that the controller is told, the person's own choice first; and a gnome-shell in their folder isn't the desktop
mkdir -p "$T/rt/luma-hold" "$T/own"; cp sys/shell-env "$L/"; printf '#!/bin/sh\nenv > "%s"\n' "$T/had" > "$T/shell"; printf '#!/bin/sh\nexit 1\n' > "$T/own/gnome-shell"; chmod +x "$T/shell" "$T/own/gnome-shell"
for d in prairie gnome; do
  sed "s#/usr/[a-z/-]*/gnome-shell #$T/shell #; s#/usr/libexec/luma-mod-gnome/gnome-session-env#env#" "desktops/$d/start" > "$T/start"
  o() { env -u QT_IM_MODULE -u QT_IM_MODULES -u XMODIFIERS PATH="$T/own:$PATH" LUMA_FIRST=1 XDG_RUNTIME_DIR="$T/rt" LUMA_DESK=$d "$@" bash "$T/start"; for f in "$T/had" "$T/rt/luma-hold/$d.env"; do for v in XDG_MENU_PREFIX=gnome- "${w[@]}"; do grep -qxF "$v" "$f" || { echo "$d: $f lacks $v"; exit 1; }; done; done; }
  w=("QT_IM_MODULES=wayland;ibus" QT_IM_MODULE=ibus XMODIFIERS=@im=ibus); o; w=(QT_IM_MODULES=fcitx QT_IM_MODULE=fcitx XMODIFIERS=@im=fcitx); o "${w[@]}"
done
# the agent for SSH keys: started and told, unless it is switched off
printf '#!/bin/sh\ncase "$*" in *is-enabled*) [ ! -e "%s/off" ] ;; *start*) : > "%s/agent" ;; *show*) [ ! -e "%s/agent" ] || echo SSH_AUTH_SOCK=/x/ssh ;; esac\n' "$T" "$T" "$T" > "$T/fake/systemctl"
g() { env -u SSH_AUTH_SOCK LUMA_SYSTEMCTL="$T/fake/systemctl" bash -c '. sys/shell-env "$1"; echo "$SSH_AUTH_SOCK"' - "$T/x.env"; }
: > "$T/off"; is "$(g)" ""; [ ! -e "$T/agent" ]; rm "$T/off"; is "$(g)" /x/ssh
# Hyprland starts its services itself: not before the controller has told them their display. What a program begun in Hyprland starts never waits
mkdir -p "$T/rt/luma-hold"; sed 's#exec /usr/bin/systemctl#exec echo#' sys/shim/systemctl > "$T/shim"; w() { XDG_RUNTIME_DIR=$T/rt LUMA_DESK=$1 timeout 0.5 bash "$T/shim" --user start "$2" || true; }
t=hyprland-session.target; is "$(w hyprland $t)" ""; is "$(w hyprland x)" "--user start x"; is "$(w cosmic $t)" "--user start $t"; : > "$T/rt/luma-hold/hyprland.told"; is "$(w hyprland $t)" "--user start $t"
echo "switch: good"
