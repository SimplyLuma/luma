# luma-hold

Keeps apps open when the desktop ends, and lets another desktop take their place on the screen.

Every desktop's session program is `pkg/luma-hold-session NAME USUAL..`: Prairie's entry (`wayland-sessions/gnome.desktop`, Luma OS' own) and the Mods' (`session-bound`) start it. The desktop used last is the account's saved session, so a Luma without this signs in to it as well. The usual session comes instead, in the same sign-in, when the controller doesn't say within a second that it is there, when the hold doesn't answer or no desktop starts on it, beside another person, over the network, and for who switched it off (`luma-hold off`, Mods; it lasts). After two failures it isn't tried again until the next version of Luma. A failure is also a desktop that comes up and falls again and again, so that the login screen comes back, and a hold that falls twice in one sign-in; a minute without a fall, or a sign-out, is none. A desktop that hangs is given up after 60 s (Prairie) or 90 s (`src/signin.rs`). Why is in `$XDG_RUNTIME_DIR/luma-hold-not`. `tests/os/gate/apps-stay-open.sh` tries all of it. Every app has a process of its own in the hold: a fault there ends that app only. When the keeper of these processes ends, it is started again and the apps go on.

A sign-in that fails goes on by itself: the desktop used last, then Prairie, then the usual Prairie without the hold. Prairie as a way back is not saved: the next sign-in tries the desktop that the person chose again. One that failed at two sign-ins in a row (it didn't start, or fell four times without being there for a minute) is left out by itself, with that version of Luma: Prairie comes at once, and Mods asks whether to try again. Changing to it, turning it on again or an update of it does. Its failures (`/var/lib/luma-hold/UID.failed-NAME`) don't count against the hold; Prairie's do.

## Parts

| Part | Job |
|---|---|
| `luma-hold` (`src/main.rs`) | The keeper: the Wayland socket apps get, the control socket, whose the clipboard is. It forks a process for every connection. |
| `hold:APP` (`src/app.rs`, `src/client.rs`) | One connection to the app and one to the compositor that runs. It records the state of every object and replays it into the next compositor. |
| `swapd` (`src/bin/swapd.rs`) | The controller, a root service. Starts each desktop in a login session of its own on a second VT, moves the apps, switches the VT, ends the desktop before. |
| `curtain` (`src/bin/curtain.rs`) | During a change only: reads the last picture from the kernel, shows it above the new desktop and dissolves it. |
| `channel` (`src/bin/channel.rs`) | Owns Mutter's service channel, so windows opened through it are held too. |
| `libluma_hidden.so` (`src/hidden.rs`) | Preloaded into a compositor that has to start while it is not on the screen. |
| `desktops/NAME` | How a desktop starts, tells that it is ready, and ends. |

X11 apps use `xwayland-satellite`, which is a client of the hold like any other. `xsettings` (`src/bin/xsettings.rs`) completes the XSETTINGS list it keeps with the person's theme, fonts and pointer, and `ibus-x11` composes letters; both end with it.

The hold never opens a display or an input device. Each compositor drives the hardware itself, so direct scanout, variable refresh and HDR stay as they are.

## A change

1. `look NAME`: the next desktop starts hidden. The one on the screen stays usable.
2. `to NAME` (`growing`: Mods' gallery covers the screen itself and gets the picture of the next desktop, `src/eye.rs`; otherwise the curtain does): the hold connects every app to the next compositor, creates its objects again in their order, and commits the last picture of each window.
3. When the next desktop has shown a complete picture under the curtain, the VT is switched and the curtain dissolves. The desktop before ends.

If the next desktop doesn't get ready, the apps stay where they are and the change is given up. A desktop that crashes leaves the apps with the hold until it is back.

## A sign-in

`graphical-session.target` begins as soon as the first desktop has its socket and the user manager its environment (`tell` in `src/bin/swapd.rs`), never before: services read `XDG_CURRENT_DESKTOP` and `WAYLAND_DISPLAY` once, when they start, the portals first of all. Then `luma-hold/NAME.told` appears; Plasma and Hyprland start their own services after it. When the desktop is there the session program tells GDM so (`RegisterSession`, `RegisterDisplay`), which then ends the login screen behind it.

## Replay

Driven by the protocol XML in `proto/`. A request creates an object, sets a value that the last one wins, adds to a value, or is momentary; the few exceptions are in `src/client.rs`. Apps see one fixed list of globals whatever desktop runs (`PROMISED` in `src/main.rs`); what a compositor lacks is answered by the hold. `OFFERED` beside it: what an app hears of only while the desktop in use has it (windows hidden from recordings, blur, file dialogs tied to their window, tabs torn off). An app that was there before hears of it when a desktop with it comes; in one without it the app's requests end in the hold, and what it wanted doesn't happen: a window that hides from recordings can be recorded in GNOME, KDE, Hyprland and COSMIC.

A session on the hold has to give apps all that the usual one does. `tests/parity.sh` compares the two in a test computer and names what is known to be missing. Two things don't go through the hold: the parts of the desktop itself (`shell` in `desktops/NAME/conf`) and `luma-borrowd`, which Mutter knows by the group of its peer: a drop-in gives it Prairie's own socket, `desktops/prairie/leave` brings home what is lent before a change, `after` starts it again.

## Processes

- The process of an app makes the connection to the compositor, so a compositor that kills the client of a window that hangs reaches this process and no other. The keeper then ends the app, if it is still there after 1.5 s; for a Flatpak that the service channel connected in the name of its D-Bus proxy (Filer), all of it. Prairie knows the app itself (below) and still ends this process: a number may be another program's by then.
- Keeper and apps talk over a `SOCK_SEQPACKET` pair (`src/talk.rs`). The keeper's ends are stored with the service manager (`FDSTORE`), with the listening sockets and a file with the little the keeper knows. After a fault, a watchdog timeout or `renew` the next keeper takes them up. Apps that are open go on in the program they were started with; `talk::FORMAT` changes when the two could not talk any more, and `renew` is refused then.
- An app's process that does not answer is left out after 250 ms.
- Limits for each app: 512 MB of memory, 1024 files that wait for their message, 16 MB that wait to be sent, 200 connections of one program. Windows hang on each other 200 deep at most.
- What was copied is read at once (one text, one picture, 8 MB) and stays when its app closes, except what a password manager marks.
- X11 apps share one `xwayland-satellite`. "Force Quit" on one of them ends that one (src/x11.rs), if it is certain which one was meant: GNOME says so; elsewhere it is the one that was asked to close in the last 15 seconds and hangs, or the only one. Otherwise nothing is ended, and the one in use is asked to close; a fault of `xwayland-satellite` itself still ends all of them.

## Keys during a change

The controller reads the keyboards and passes every key on in the kernel's order; the compositors deliver what they read. The process of the app in use compares both by the kernel's time, key and direction and alone decides (state machine in `src/keys.rs`): the new compositor becomes the source only after it has given the keyboard to the window, stayed with that for a second and delivered a key the app has already had. Until then a letter goes down and up at once, so a late release repeats nothing. If the compositor takes the keyboard away the keys wait, up to 4 s: they go to the window when it gets the keyboard back, to another held window if that one gets it, to nobody if none does or the screen is locked. It ends at once at a key the compositor takes for itself, at a click elsewhere, at a lock, and after 8 s in which nothing was typed.

Not covered: a half-composed text of an input method is written as it stands when the change begins. A dead key pressed just before the change, when the old compositor's input method composes, is lost; the letter after it is not. A key held down through the end of a change stops repeating.

## Security

- The hold sees what a compositor sees: windows, input and clipboard of every app. It has no network and can't read the person's files (`sys/luma-hold@.service`).
- For the kernel every app of a desktop is this program. So each line says for which process it is, with the number of its pidfd, in the name of its socket (`src/who.rs`); Prairie looks that process up itself and believes the name of this service's processes only (`meta-wayland-client-hold.c`). An app nobody can name for certain is a sandboxed and unknown one. A connection the service channel asked for is the app's that asked.
- Only the root controller holds the control socket. `/run/luma-swap/ask` answers the person at the active session.
- A change is refused while the screen is locked. "Not known" counts as locked, and a desktop that can't be locked when it has to be is never shown.

## Tests

`cargo test`: `tests/hold` runs the program between made-up apps and compositors (killed clients, wrong messages, keys, leaks, floods, clipboard, monitors, a killed keeper). `LUMA_FUZZ=3600 cargo test --release --test hold -- --ignored fuzz` sends random messages while compositors come and go, `.. a_day` opens and closes windows by the thousand. `tests/switch.sh`: `luma-hold on|off` and the sign-in's way back, and Hyprland's services. `tests/signin.sh PERSON`: in a test computer after a sign-in, whether the portals know the desktop.
