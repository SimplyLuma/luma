# org.projectluma.Borrow1

`src/luma-borrow/dbus/org.projectluma.Borrow1.xml`. Who uses what:

| Caller | Uses |
|---|---|
| Hop viewer | The drag leaves its edge: `Borrow(device, "", window, {x, y, source: "hop"})`. The window under the pointer comes from the host's Shell over Hop's own tunnel (`window-at x y` → id) |
| Glide | `Borrow` or `ShowOn` when a drag crosses (`source: "glide"`) |
| Shell | Edge, tab and badge for windows in `windows` of sessions with direction `borrowed`; the placeholder and "Bring back" for `lent`; `ShowOn` in the window menu; `WindowsOn` for "Bring here"; the password box and `Authenticate` |
| Settings | `Devices`, `Revoke`, the person's own switch |
| Depot | `Devices`; icons that live elsewhere come later (`Borrow` with a session and `source: "icon"`) |

Rules: a method returns at once; the outcome is a signal with the `request`. Unknown sessions are ignored. `Authenticate`
is accepted from the Shell only. Titles and app ids stay off the log. `ShowOn` asks the other device to `Borrow`; the
viewer always opens the connection's session, so there is one way through the rules.
The interface has room for later: `engine`, `source` and unknown keys.
