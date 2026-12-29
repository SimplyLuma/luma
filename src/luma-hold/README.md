# luma-hold

Keeps apps open when the desktop ends, and lets another desktop take their place on the screen.

Used by a person who chose another desktop in Mods, from that sign-in on (`luma-hold on PERSON DESKTOP`; `luma-hold off` takes it back). For everybody else nothing of it runs: no unit is enabled and no session file is installed. If the hold crashes, the apps it holds end, as they do when a compositor crashes without it.

A sign-in that fails goes on by itself: the desktop used last, then Prairie, then the usual Prairie without the hold.

## Parts

| Part | Job |
|---|---|
| `luma-hold` (`src/main.rs`) | The Wayland socket apps get. One connection to the app and one to the compositor that runs. It records the state of every object and replays it into the next compositor. |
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

## Security

- The hold sees what a compositor sees: windows, input and clipboard of every app. It has no network and can't read the person's files (`sys/luma-hold@.service`).
- Only the root controller holds the control socket. `/run/luma-swap/ask` answers the person at the active session.
- A change is refused while the screen is locked. "Not known" counts as locked, and a desktop that can't be locked when it has to be is never shown.

## Tests

`cargo test`: windows come back in the next compositor, an app draws for it ahead, damaged input from an app or a damaged state is refused. `tests/switch.sh`: `luma-hold on|off` and the sign-in's way back.
