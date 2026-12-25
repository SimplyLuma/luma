# Wire format

`src/luma-borrow/proto` is the definition. This page says what types cannot.

## Connection

`luma-hop-net`, ALPN `luma-borrow/1`, own UDP port, found and trusted as Hop's (account member list, device
keys). Needed from `luma-hop-net`: ALPN as a setting, `max_datagram_frame_size`, stream priorities. TLS binds
both device keys; `Hello.device` must be the device of that key, else `NotMine`.

1. Both send `Hello`. The version is the smaller `max_version`, if both allow it; else `Goodbye(Version)`.
2. The host sends `Granted`, or `Failed(NeedPassword)` and waits for `Prove`. Nothing but `Hello`, `Prove`, `DragOut`,
   `Held`, `DragBack` and `Goodbye` is accepted before `Granted`. 10 s for `Hello`, 120 s for `Prove`, three tries for each connection.
   `Invite` is allowed too: "Show on" dials the device that is to show the window and asks it to borrow, and that device
   then connects back as the viewer, with every rule above.
3. The viewer sends `Environment`, then what it likes.

**Who may borrow** is one function in `luma-borrowd`: `grants::allowed(peer, now) -> Decision`. It is asked
before `Granted`, before every `Take`, and when the member list, the grants or a screen lock change. Today: on the
member list, password proved once (`luma-hop-auth`, `op=check`: the lockout is Hop's, nothing is unlocked or signed in, and only `luma-borrowd` may ask), viewer has a screen lock and
is unlocked (`Environment.lock`; locking it stops pictures and input at once and the session waits; the host cannot check more). A
stricter rule changes that function only.

## Growing

- Fields are added at the end of a message. Older readers ignore them, so a new field must be harmless when
  ignored. A reader of the same version never sees a message that is too short.
- Types with `0x8000` are skipped by readers that do not know them. Any other unknown type ends the connection.
- Structs inside lists never grow; a new message carries more.
- `Hello.features`: use a thing only when both sides have the bit.
- A change that fits none of this is `luma-borrow/2`; both are offered for a year.

## Lanes

`InputPacket.number` goes up by one with every datagram; a `motion` from an older one than the last is dropped. A viewer
puts `Move` before `Button` and `Axis` when the pointer moved since the last event: positions are not repeated.

| Lane | Carrier | Priority | When late |
|---|---|---|---|
| input | datagram `i`, all unacknowledged events repeated in each, `k` acknowledges | 5 | repeated after 8 ms, then with the round trip |
| control | stream `c`, bidirectional, one | 4 | ordered |
| sound | datagram `a` | 3 | dropped after 60 ms |
| picture | stream `d`, one for a drag | 1 | shown when it is there |
| scene | stream `s`, one for a surface and history; `r` repeats a small frame once after 8 ms | 2 | ordered |
| video | datagram `v` | 1 | dropped; a lost key frame asks `Refresh` |
| pixels | stream `p`, one for each frame | 0 | an unfinished older frame is reset |

`WindowState` names the frame of each surface. The viewer draws it when it has all of them; a newer
`WindowState` replaces one that waits. `base` of a pixel frame is a frame the viewer confirmed with
`FrameShown`, so a reset frame never breaks the next.

## The drag

A window goes over the edge of Hop (shell.md, "The drag"): `DragOut`, `DragWindow`, then the host sends the PNG of that window
by itself on a stream `d` (at most 32 MiB, 4096 x 4096). There is no message that asks for a picture, so none can name
another window. `DragBack` when it stays there; a new `DragOut`, or the end of the connection, does the same.

`DragOut`, `Held` and `DragBack` are allowed before `Granted`: the person sees that screen in Hop already. The host does not take
the viewer's word for it. It asks its own Hop service which devices look at this screen now; Hop knows them by the key of
their connection, and the device must be the one whose key this connection proved. `Take` needs `Granted` as always.

## Flow

The app draws one frame ahead at most: the host asks Mutter for the next frame (`frame_done`) when the number of
frames between `WindowState` and `FrameShown` is below `1 + round trip × refresh`, at most 8, and the send queue
holds less than one frame. `FrameShown` missing for 5 s, or the connection silent for 10 s: *waiting*. A
connection that comes back within 30 s goes on; then `Take` again (state `Waiting`).

## Limits

Everything received is hostile, also from an own device. The decoder holds one message of 64 KiB; every text
and list has its limit in its type; `check()` has the ranges. In `luma-borrowd`: 64 streams of a kind, 64
sessions, 256 windows, 256 surfaces of a window, scene frame 16 MiB, pixel frame 64 MiB and `width × height × 4`
of a known surface, 512 MiB for a viewer in all, 100 `Take` a minute. A broken stream ends the connection
(`Goodbye(Protocol)`); a broken datagram is dropped. Pictures, scenes and video are decoded only in
`luma-borrow-view`, in its sandbox (no network, no home, seccomp), never in `luma-borrowd`.

A `WindowOpen` with kind `Toplevel` and no `Take` before it is a window the viewer's input has just opened in the session's
app or, for a link, in another. It belongs to the session. `Commit`, `Preedit` and `Delete` are one step each for the text
field; the viewer sends no `Key` for a key its input method used.

A keymap is names, not text: the host compiles them with its own xkeyboard-config. Unknown names: `us`.

## Problems

`Failed` answers one request and the connection lives. `Goodbye` ends it. `Problem` is for programs; the Shell
chooses the words. `detail` is for logs and never holds a title, a path or a password.
