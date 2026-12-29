# org.projectluma.Borrow1

`src/luma-borrow/dbus/org.projectluma.Borrow1.xml`. Who uses what:

| Caller | Uses |
|---|---|
| Hop viewer | Nothing here: it tells its Shell that a drag leaves (`PullOut`, shell.md) |
| Glide | `Borrow` or `ShowOn` when a drag crosses (`source: "glide"`) |
| Shell | The drag: `DragOut`, `DragPicture`, `DragBack`, `Borrow`. Edge, tab and badge for windows in `windows` of sessions with direction `borrowed`; the placeholder and "Bring back" for `lent`; `ShowOn` in the window menu; `WindowsOn` for "Bring here"; the password box and `Authenticate` |
| Settings | `Devices`, `Revoke`, the person's own switch |
| Depot | `Devices`; icons that live elsewhere come later (`Borrow` with a session and `source: "icon"`) |

Rules: a method returns at once; the outcome is a signal with the `request`. Unknown sessions are ignored. `Authenticate`
is accepted from the Shell only. Titles and app ids stay off the log. `ShowOn` asks the other device to `Borrow`; the
viewer always opens the connection's session, so there is one way through the rules.
The interface has room for later: `engine`, `source` and unknown keys.

The password is always the one of the computer the app runs on, and it is asked where the person is. After `Borrow` that
is the other computer's: `Authenticate` sends it there. After `ShowOn` it is this computer's own: `need-password` comes
before the other computer hears of the window, `Authenticate` checks it here, and only then is the window offered. What
goes wrong over there is `failed` here after 15 s; nobody is asked anything at the other computer.

A closed box is `Cancel`: the request is over and nothing more is said of it. The other computer waits two minutes for a
password; after that the request ends with `failed`, never with `need-password` again. The password crosses the session bus
as a string: a program outside a sandbox that watches the person's bus could read it, as it could read the keys. A file
descriptor instead is owed.
