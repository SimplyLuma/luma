# luma-hold

Keeps apps open when the desktop ends, and lets another desktop take their place on the screen.

Used by a person who chose another desktop in Mods, from that sign-in on (`luma-hold on PERSON DESKTOP`; `luma-hold off` takes it back). For everybody else nothing of it runs: no unit is enabled and no session file is installed. Every app has a process of its own in the hold: a fault there ends that app only. When the keeper of these processes ends, it is started again and the apps go on.

A sign-in that fails goes on by itself: the desktop used last, then Prairie, then the usual Prairie without the hold.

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

X11 apps use `xwayland-satellite`, which is a client of the hold like any other.

The hold never opens a display or an input device. Each compositor drives the hardware itself, so direct scanout, variable refresh and HDR stay as they are.

## A change

1. `look NAME`: the next desktop starts hidden. The one on the screen stays usable.
2. `to NAME` (`growing`: Mods' gallery covers the screen itself and gets the picture of the next desktop, `src/eye.rs`; otherwise the curtain does): the hold connects every app to the next compositor, creates its objects again in their order, and commits the last picture of each window.
3. When the next desktop has shown a complete picture under the curtain, the VT is switched and the curtain dissolves. The desktop before ends.

If the next desktop doesn't get ready, the apps stay where they are and the change is given up. A desktop that crashes leaves the apps with the hold until it is back.

## Replay

Driven by the protocol XML in `proto/`. A request creates an object, sets a value that the last one wins, adds to a value, or is momentary; the few exceptions are in `src/client.rs`. Apps see one fixed list of globals whatever desktop runs (`PROMISED` in `src/main.rs`); what a compositor lacks is answered by the hold.

## Processes

- The process of an app makes the connection to the compositor, so a compositor that kills the client of a window that hangs reaches this process and no other. The keeper then ends the app, if it is still there after 1.5 s.
- Keeper and apps talk over a `SOCK_SEQPACKET` pair (`src/talk.rs`). The keeper's ends are stored with the service manager (`FDSTORE`), with the listening sockets and a file with the little the keeper knows. After a fault, a watchdog timeout or `renew` the next keeper takes them up. Apps that are open go on in the program they were started with; `talk::FORMAT` changes when the two could not talk any more, and `renew` is refused then.
- An app's process that does not answer is left out after 250 ms.
- Limits for each app: 512 MB of memory, 1024 files that wait for their message, 16 MB that wait to be sent, 200 connections of one program. Windows hang on each other 200 deep at most.
- What was copied is read at once (one text, one picture, 8 MB) and stays when its app closes, except what a password manager marks.
- A fault of X11 apps' `xwayland-satellite`, or ending it, ends all X11 apps: for the compositor and for the hold they are one client.

## Keys during a change

The controller reads the keyboard and the hold gives the keys to the window that had it. When the new compositor takes the keyboard away from that window the keys wait, and after half a second they are nobody's. It ends at once at a click or touch, at a key that belongs to the desktop (Super, Alt+Tab, Ctrl+Alt+anything, lock), and by itself 8 s after the apps have arrived.

## Security

- The hold sees what a compositor sees: windows, input and clipboard of every app. It has no network and can't read the person's files (`sys/luma-hold@.service`).
- Only the root controller holds the control socket. `/run/luma-swap/ask` answers the person at the active session.
- A change is refused while the screen is locked. "Not known" counts as locked, and a desktop that can't be locked when it has to be is never shown.

## Tests

`cargo test`: `tests/hold` runs the program between made-up apps and compositors (killed clients, wrong messages, keys, leaks, floods, clipboard, monitors, a killed keeper). `LUMA_FUZZ=3600 cargo test --release --test hold -- --ignored fuzz` sends random messages while compositors come and go, `.. a_day` opens and closes windows by the thousand. `tests/switch.sh`: `luma-hold on|off` and the sign-in's way back.
