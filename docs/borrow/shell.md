# luma-borrowd and the Shell

**Who a borrowed window is.** The tag `borrow:<session>:<window>` and the session's `pid`, as in `view.md`. The Shell
draws the edge for that window and no other, and logs a process that only says so. A session's `windows` counts too: only
`luma-borrowd` can put it there.

**What the Shell shows for a session**

| `direction` | `state`, `line`, `why` | |
|---|---|---|
| borrowed | shown, good | Edge, tab with Give back |
| borrowed | shown, slow | The tab says so |
| borrowed | waiting, `asleep` | The last picture blurred, Wake it up (`Wake`), Put away (`PutAway`) |
| borrowed | waiting, anything else | The same after 0.7 s, without Wake it up |
| lent | shown, waiting | The placeholder in the window's place, Bring back (`GiveBack`) |

`Wake(session)` wakes the host and resumes; until then the cover says "Waking". `why` is a key of the session.

**A question on the other computer.** `asking` is a key of a borrowed session: a permission, a password or "open with" waits for
a person at the computer the app runs on. The tab opens and says so until the key is false again; nothing of the question is
shown. Two sources: Mutter for questions that are windows (`asking` of `luma_borrow_window_v1`), the Shell there for its own
dialogs with `Asking(window, asking)`: permissions, location, screen sharing, polkit, keyring. The last two may not know whose
question it is; then every lent window says so.

**Where a borrowed window is** the Shell says with `Placed(session, window, frame, area)`: a Wayland client cannot know its place,
and the app's menus have to open to the free side. In the window's own coordinates the work area is `area` minus the frame's `x` and `y`.

**What `luma-borrowd` asks the host's Shell**, on `org.gnome.Shell`, `/org/projectluma/BorrowShell`, interface
`org.projectluma.BorrowShell1`. Only the owner of `org.projectluma.Borrow1` gets an answer; the object exists only while
that name does. A locked computer answers with nothing.

| Method | |
|---|---|
| `Windows() -> aa{sv}` | What can be shown elsewhere, the topmost first. `WindowsOn` of the other device returns this, plus `session` |
| `WindowAt(x i, y i) -> a{sv}` | The same for the window seen at that point of the stage; empty when it can't leave |

Keys: `window t` (what `ShowOn` and `Borrow` take), `app_id s`, `title s`, `x y width height i` (the frame, stage
coordinates).

## The drag

Hop shows another device; a person moves a window there, on over the edge of Hop, and lets go.

1. The left button alone is held and the pointer is 24 px outside the picture: `luma-hop-viewer` calls `PullOut` of **its** Shell.
2. The Shell asks `DragOut(device)`. `luma-borrowd` passes it to the host's `luma-borrowd`, that one to its Shell.
   Empty is the usual answer (a selection, a scroll bar): nothing happens, on neither side.
3. The host's Shell ends the move, puts the window back and draws a dashed outline in its place. The viewer's Shell takes
   the pointer and has the window under it: first what Hop shows of it, then `DragPicture`.
4. Let go outside: `Borrow(device, "", window, {x, y, width, height, source: "hop"})`. The window with that `request`
   comes up in the place of the picture. Failed, or Escape: `DragBack(…, false)`. Back inside Hop: `DragBack(…, true)`.

`DragOut` is answered for a device that is granted, and for one that Hop shows this screen to right now: it sees the
window already. `Borrow` asks for the password as always. One window at a time. When the line to a device is lost, or it
asks for the next one, `luma-borrowd` calls `DragBack(window, false)` itself. A picture has at most 4096 x 4096 pixels.

On the host's `BorrowShell1`, for `luma-borrowd`:

| Method | |
|---|---|
| `DragOut(device s) -> a{sv}` | The keys above, `x` and `y` where it went back to, from the corner of the primary screen, which is the one Hop shows, `width` and `height` as it was under the pointer, and `grab_x grab_y d` (the pointer in the frame, 0 to 1), `radius i`, `scale d` (screen pixels for one unit). `device`: who asks, for the rule above |
| `Held(device s) -> held b` | Whether a window that could leave is being moved; the same rule, no side effect. For the hint at a full screen Hop's lower edge |
| `DragPicture(window t) -> ay` | PNG of the frame. The viewer's `luma-borrowd` decodes it (memory safe, size checked), never the Shell |
| `DragBack(window t, moving b)` | |

On the viewer's, for the owner of `org.projectluma.Hop`:

| Method | |
|---|---|
| `PullOut(device s, options a{sv}) -> outcome s` | `x y width height d`: the picture in the window (its surface's coordinates), `shown_x shown_y shown_width shown_height i`: the part of the screen it shows, in screen pixels; `touch b`; `push b`: Hop is full screen and the pointer near the lower edge; the Shell asks `Held`, shows the way and waits for a push past the edge. The answer comes when it is over: `nothing` (go on as if nothing had been asked), `gone` (release the button there: here it was let go or taken back), `back` (the pointer is over the picture again with the button down, and the window moves on with it) |

Until the answer the viewer sends no release for that button, also when it loses the keyboard: the Shell has the pointer.
