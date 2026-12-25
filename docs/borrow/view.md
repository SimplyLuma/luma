# luma-borrowd and luma-borrow-view

`luma-borrowd` on the viewer starts `/usr/libexec/luma-borrow-view`, one process for each session, with a
`SOCK_SEQPACKET` unix socket as fd 3 (`socketpair`, `CLOEXEC` off for that one) and nothing else. The program
connects to Wayland, starts its threads, locks itself in (below) and only then reads the socket.

One packet is one message of at most 128 KiB: `u8 kind`, body as in the wire crate, at most one fd (`SCM_RIGHTS`).

| Kind | To the view | |
|---|---|---|
| `c` | `u16 type`, body of a control message | Every host message about windows, cursor, drag, text input |
| `p` | `PixelStream`, then the bytes | More than 64 KiB: a memfd with exactly `length` bytes instead, sealed with `F_SEAL_SHRINK \| F_SEAL_WRITE` |
| `s` | `SceneStream`, `SceneFrame`, then the bytes or a memfd | For the scene helper, later; refused until the lane exists |
| `v` | `VideoPart` | Datagrams as they came; the view puts them together |

| Kind | From the view | |
|---|---|---|
| `c` | `WindowConfigure`, `WorkArea`, `WindowClose`, `FrameShown`, `Refresh` | Anything else: the view was taken over. End the session |
| `m` | `Motion` | The newest position only counts |
| `e` | `u32 time_ms`, `InputEvent` | In order; `luma-borrowd` numbers and repeats them |

After a break the host opens every window again. The view keeps its windows, so `luma-borrowd` passes a `WindowOpen` on once
only, and `WindowClosed` for what closed meanwhile. Frame numbers go on rising.

`luma-borrowd` checks sizes (`length`, the 64 KiB packet) and passes everything on. It never looks into pictures.
A frame whose stream was reset is never given to the view. The view ends when the socket closes, and its windows with
it; when the view ends first, the session is *waiting*.

**Who a window is.** The host's app id and, with `xdg-toplevel-tag-v1`, the tag `borrow:<session as hex>:<window>`. Both
are set before the first commit, so the Shell knows them when the window appears. `luma-borrowd` passes the session in
`LUMA_BORROW_SESSION` (hex). Any app can set such a tag, so by itself it proves nothing: the Shell believes it only when
the window's process, as the compositor knows it (`meta_window_get_pid()`), is the `pid` that `luma-borrowd` has in
`Sessions` for that session. Icons are the Shell's business.

**Scenes, later.** A separate sandboxed helper (GSK, fonts) draws the scene and hands `luma-borrow-view` finished
buffers, DMA-BUF or shm with damage, so the view itself never links GTK.

**Frames.** The view shows a `WindowState` when every surface has the frame it names, on the next refresh of the
screen, and answers `FrameShown` when the compositor has taken it. It keeps, for each surface, the newest `base` it was
told and everything after it. A picture never waits in line: when two states are complete, the newer one is shown.

**Size.** The view asks for a new size with `WindowConfigure` and keeps showing the old picture at its old size until a
`WindowState` with the new one is complete. Nothing is ever stretched.

**Popups** are `xdg_popup`s without a grab, because the grab is the host's: a press in another window of the same app goes
there as input, and when the app loses the keyboard the view sends `DismissPopups`.

**Locked in:** `PR_SET_NO_NEW_PRIVS`, not dumpable, Landlock without any path and without TCP, a seccomp list
without `socket`, `connect`, `open`, `exec` and friends. What stays open are the fds of fd 3, Wayland and its
buffers. Fonts, themes and the GPU are not needed for pixels.
