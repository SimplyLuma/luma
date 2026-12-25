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

**What `luma-borrowd` asks the host's Shell**, on `org.gnome.Shell`, `/org/projectluma/BorrowShell`, interface
`org.projectluma.BorrowShell1`. Only the owner of `org.projectluma.Borrow1` gets an answer; the object exists only while
that name does. A locked computer answers with nothing.

| Method | |
|---|---|
| `Windows() -> aa{sv}` | What can be shown elsewhere, the topmost first. `WindowsOn` of the other device returns this, plus `session` |
| `WindowAt(x i, y i) -> a{sv}` | The same for the window seen at that point of the stage; empty when it can't leave |

Keys: `window t` (what `ShowOn` and `Borrow` take), `app_id s`, `title s`, `x y width height i` (the frame, stage
coordinates).
