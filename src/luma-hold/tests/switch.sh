#!/bin/bash
# The switch and the way back to the usual session, in a folder instead of a system.
set -eu; cd "$(dirname "$0")/.."; T=$(mktemp -d); trap 'rm -rf "${T:?}"' EXIT; export LUMA_HOLD_ROOT=$T; U=$(id -nu); A=$T/var/lib/AccountsService/users/$U
W=$T/usr/share/wayland-sessions; C=$T/usr/share/luma/desktops; I=$(id -u); K=$T/var/lib/luma-hold/$I
mkdir -p "$W" "$T/etc" "$T/bin" "$(dirname "$A")"; : > "$W/gnome.desktop"; : > "$W/plasma.desktop"; for d in prairie:gnome kde:plasma; do mkdir -p "$C/${d%:*}"; printf 'compositor %s\nentry %s\n' "$T/bin/${d%:*}" "${d#*:}" > "$C/${d%:*}/conf"; done
printf '[User]\nSession=gnome\nIcon=/x\n' > "$A"; cp "$A" "$T/was"; printf "OSTREE_VERSION='1'\n" > "$T/etc/os-release"
is() { [ "$1" = "$2" ] || { echo "expected '$2', got '$1'"; exit 1; }; }
unset XDG_RUNTIME_DIR; export HOME=$T/home XDG_SEAT=seat0; h() { bash pkg/luma-hold "$@"; }
# everybody has it; off stays off, and the account is not touched by either
is "$(h status)" on; h off >/dev/null; is "$(h status)" off; h off >/dev/null; h on >/dev/null; is "$(h status)" on; is "$(sort "$A")" "$(sort "$T/was")"
# Mods says it in one word, with the desktop to sign in to
h on "$I:kde" >/dev/null; grep -qx Session=plasma "$A"; if h on "$I:../x" >/dev/null; then exit 1; fi
# from the time when it was a session of its own: it becomes the desktop's, and off is off there too
S=$T/usr/local/share/wayland-sessions/luma-hold.desktop; mkdir -p "$(dirname "$S")"
for w in on off; do : > "$S"; echo kde > "$K.desktop"; : > "$T/var/lib/luma-hold/$U.before"; sed -i 's/^Session=.*/Session=luma-hold/' "$A"; h $w >/dev/null; grep -qx Session=plasma "$A"; [ ! -e "$S" ]; [ ! -e "$K.desktop" ]; done
sed -i 's/^Session=.*/Session=other/' "$A"; h on >/dev/null; grep -qx Session=other "$A" # chosen meanwhile
# the session program
export XDG_RUNTIME_DIR=$T/run; mkdir -p "$XDG_RUNTIME_DIR"; F=$HOME/.local/state/luma-hold-failed; not() { cat "$XDG_RUNTIME_DIR/luma-hold-not" 2>/dev/null || echo held; }
printf '#!/bin/sh\n' > "$T/bin/prairie"; chmod +x "$T/bin/prairie"; cp "$T/bin/prairie" "$T/bin/kde"
L=$T/lib; mkdir -p "$L"; printf '#!/bin/sh\necho usual $*\n' > "$T/usual"; printf '#!/bin/sh\nexit 0\n' > "$L/luma-hold"; chmod +x "$T/usual" "$L/luma-hold"; export LUMA_SWAP_LIB=$L LUMA_USUAL_SESSION=$T/usual; s() { bash pkg/luma-hold-session "$@" 2>/dev/null; }
printf '#!/bin/sh\n[ $# = 6 ] || exit 1\necho "$6" >> "%s"\n' "$T/gdm" > "$T/busctl"; printf '#!/bin/sh\necho "$*" >> "%s"\n' "$T/ctl" > "$T/systemctl"; chmod +x "$T/busctl" "$T/systemctl"; export LUMA_BUSCTL=$T/busctl LUMA_SYSTEMCTL=$T/systemctl
is "$(s prairie)" usual; is "$(not)" failed; [ ! -e "$F" ]                   # not installed: nothing is tried
says() { printf '#!/bin/sh\n[ "$1" != now ] || { cat "$0.now" 2>/dev/null || echo "error nobody is signed in"; exit; }; shift; echo "$*" >> "%s"; set -- login "$@"\n%s\n' "$T/tried" "$1" > "$L/swapd"; chmod +x "$L/swapd"; : > "$T/tried"; }
tried() { tr '\n' ' ' < "$T/tried"; }
# over the network, or an answer that this is no sign-in at this screen: the usual session, nothing is tried or counted
says 'echo ok'; for x in "" seat1; do is "$(XDG_SEAT=$x; s prairie)" usual; is "$(not)" elsewhere; done; is "$(tried)" ""; [ ! -e "$F" ]
echo "now prairie kde" > "$L/swapd.now"; rm "$XDG_RUNTIME_DIR/luma-hold-not"; is "$(XDG_SEAT=; s prairie)" usual; is "$(not)" held; rm "$L/swapd.now" # the same person is at the screen, on the hold: the note is that sign-in's
says 'echo "error not a sign-in at this screen"'; for x in 1 2 3; do is "$(s prairie | tail -1)" usual; is "$(not)" elsewhere; done; is "$(tried)" "prairie prairie prairie "; [ ! -e "$F" ]; [ ! -e "$F.other" ]
says 'echo error no'; h off >/dev/null; is "$(s prairie)" usual; is "$(not)" off; is "$(tried)" ""; h on >/dev/null
is "$(s prairie "$T/usual" a b | tail -1)" "usual a b"; is "$(not)" failed; is "$(s prairie | tail -1)" usual; is "$(tried)" "prairie prairie "   # does not start
says 'echo ok'; is "$(s prairie)" usual; is "$(not)" left-out; is "$(tried)" ""   # twice: not tried again
says 'echo ok; echo over'; printf "OSTREE_VERSION='2'\n" > "$T/etc/os-release"; is "$(s prairie)" ok; is "$(not)" held; [ ! -e "$F" ] # but with the next version it is
says 'echo error no'; s prairie >/dev/null; s prairie >/dev/null; is "$(s prairie)" usual; sleep 1.1; h on >/dev/null; says 'echo ok'; is "$(s prairie)" ok # or when it is switched on again
# a desktop that comes up and falls again and again: twice, then the usual session; also when it falls later than the minute after which a sign-in counts as good
v() { printf "OSTREE_VERSION='%s'\n" "$1" > "$T/etc/os-release"; }
v 3; says 'echo ok; echo over fault'; for x in 1 2; do is "$(s prairie)" ok; is "$(not)" held; done; is "$(s prairie)" usual; is "$(not)" left-out; is "$(tried)" "prairie prairie "
v 4; says 'echo ok; echo well; echo over fault'; for x in 1 2; do is "$(s prairie)" ok; done; is "$(s prairie)" usual; is "$(not)" left-out
# a Mod's desktop that does so says nothing about the hold, nor does one that is left out by itself: the controller counts those
rm "$F"; for w in '' 'echo well;'; do v 5; says "echo ok; $w echo over fault kde"; for x in 1 2 3; do is "$(s kde-plasma)" ok; [ ! -e "$F" ]; done; is "$(tried)" "kde kde kde "; done
says '[ "$2" = kde ] && echo error skipped || { echo ok; echo over; }'; is "$(s kde-plasma | tail -1)" ok; is "$(not)" held; is "$(tried)" "kde prairie instead "; [ ! -e "$F" ]
: > "$K.failed-kde"; h on >/dev/null; [ ! -e "$K.failed-kde" ] # switched on: tried again
# one that ends well takes back those before it; so does one that went well for a minute and is ended from outside. Before that minute only its own doesn't count
n() { grep -cxF "version $1" "$F" 2>/dev/null || true; }
for w in 'echo over' 'echo well'; do v 5; says 'echo ok; echo over fault'; s prairie >/dev/null; is "$(n 5)" 1; says "echo ok; $w"; s prairie >/dev/null; [ ! -e "$F" ]; done
says 'echo ok; echo over fault'; s prairie >/dev/null; says 'echo ok'; s prairie >/dev/null; is "$(n 5)" 1; rm "$F"
# turned off in the first minute
says 'echo ok; exec sleep 30'; set -m; bash pkg/luma-hold-session prairie > "$T/out" 2>/dev/null & p=$!; set +m; for x in $(seq 100); do ! grep -q ok "$T/out" || break; sleep 0.1; done
is "$(n 5)" 1; sleep 0.3; kill -TERM -- -$p; wait $p 2>/dev/null || true; for x in $(seq 30); do [ -e "$F" ] || break; sleep 0.1; done; [ ! -e "$F" ]
# the login screen hears both words, and only when a desktop is there; three times if it doesn't take them, and then the journal has a line
heard() { tr '\n' ' ' < "$T/gdm"; }
: > "$T/gdm"; says 'echo error no'; s prairie >/dev/null; is "$(heard)" ""; rm "$F"; says 'echo ok; sleep 1; echo over'; s prairie >/dev/null; is "$(heard)" "RegisterSession RegisterDisplay "
printf '#!/bin/sh\n[ $# = 6 ] || exit 1 # GDM 50 takes no words with these\necho "$6" >> "%s"\n[ "$6" = RegisterSession ]\n' "$T/gdm" > "$T/busctl"; : > "$T/gdm"; bash pkg/luma-hold-session prairie >/dev/null 2> "$T/err"; for x in $(seq 60); do ! grep -q "did not take" "$T/err" || break; sleep 0.1; done
is "$(heard)" "RegisterSession RegisterDisplay RegisterDisplay RegisterDisplay "; is "$(grep -c "GDM did not take RegisterDisplay" "$T/err")" 1
# units of a hold that was ended by force are taken back before every usual session, only they, and not for somebody who is elsewhere
Y=$XDG_RUNTIME_DIR/systemd/user; G=$T/usr/share/luma/hold/user; mkdir -p "$G/a.service.d"; : > "$G/a.service.d/z.conf"; left() { mkdir -p "$Y/a.service.d"; : > "$Y/a.service.d/z.conf"; : > "$Y/a.service.d/mine.conf"; : > "$T/ctl"; }
gone() { [ ! -e "$Y/a.service.d/z.conf" ] && [ -e "$Y/a.service.d/mine.conf" ] && grep -qx -- "--user daemon-reload" "$T/ctl" && grep -q -- "--user stop luma-session.target" "$T/ctl"; }
left; h off >/dev/null; s prairie >/dev/null; is "$(not)" off; gone; : > "$T/ctl"; s prairie >/dev/null; [ ! -s "$T/ctl" ]; sleep 1.1; h on >/dev/null
v 6; says 'echo error no'; left; s prairie >/dev/null; is "$(not)" failed; gone; s prairie >/dev/null; left; s prairie >/dev/null; is "$(not)" left-out; gone
left; (XDG_SEAT=; s prairie >/dev/null); is "$(not)" elsewhere; [ -e "$Y/a.service.d/z.conf" ]; rm -r "$Y" "$G"; rm "$F"; v 7
says 'echo "error someone is signed in: ann"'; for x in 1 2 3; do is "$(s kde-plasma | tail -1)" usual; is "$(not)" "other ann"; done; is "$(tried)" "kde kde kde "; [ ! -s "$F" ]; [ ! -e "$F.other" ] # beside another person: no fault, not counted
says '[ "$2" = prairie ] && echo ok || echo error'
is "$(s kde-plasma "$T/usual" x | tail -1)" ok; is "$(tried)" "kde prairie instead "   # the desktop that was chosen, then Prairie, both on the hold
echo kde > "$K.desktop"; : > "$T/tried"; is "$(s | tail -1)" ok; is "$(tried)" "kde prairie instead "; rm "$K.desktop" # a sign-in from before
rm "$T/bin/kde"; : > "$T/tried"; is "$(s kde-plasma | tail -1)" ok; is "$(tried)" "prairie instead "  # it isn't there any more
says 'echo ok'
# apps get what the login shell sets and the person's region, not what belongs to the sign-in's own program
mkdir -p "$T/fake"; command -v bash > "$T/etc/shells"; printf 'export PATH="$HOME/.local/bin:$PATH" MINE="two words" NOTEXT=1\n' > "$HOME/.bash_profile"
printf '#!/bin/sh\necho "\x27de_DE.UTF-8\x27"\n' > "$T/fake/gsettings"; printf '#!/bin/bash\n[ "$2" = import-environment ] || exit 0; shift 2; case " $* " in *" NOTEXT "*) exit 1 ;; esac; for v; do echo "$v=${!v}"; done >> "%s"\n' "$T/told" > "$T/fake/systemctl"; chmod +x "$T"/fake/*
is "$(SHELL=$(command -v bash) PATH=$T/fake:$PATH XDG_SEAT=seat0 GDMSESSION=x LUMA_SYSTEMCTL=$T/fake/systemctl bash pkg/luma-hold-session prairie "$T/usual" "two words" 2>/dev/null | tail -1)" ok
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
