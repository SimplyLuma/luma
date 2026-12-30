# Mutter's side

`luma-borrow-host-v1.xml` is the interface, `patches/mutter/0076-*` the implementation
(`meta-borrow.c`, `meta-borrow-seat.c`, `mutter:borrow` test).

**Who may use it:** `meta_borrow_client_allowed()`. The peer's group as the kernel reports it
(`SO_PEERCRED`) must be `luma-borrow`, and its executable `/usr/libexec/luma-borrowd` when readable. The
path alone is not enough: anything of the same person can start that file with `LD_PRELOAD`, or trace it. A
setgid program ignores the first and refuses the second. `--unsafe-mode` opens it for tests.
Consequences for `luma-borrowd`: no `NoNewPrivileges=`, drop the group right after connecting to Wayland,
no GLib before that (`G_MESSAGES`, `DBUS_*` are ignored in setgid programs).

**What a window goes through:** `attach_window` → hidden on this computer, skipped by task lists, never
focused → the client gets the size, the scale and `suspended` stays off → frames only on `frame_done` →
popups and dialogs join before they are shown → `give_back`, or the end of the connection for any reason → same
place, size and tile as before.

**Second focus:** the client's own `wl_pointer`, `wl_keyboard` and `wl_touch` get events from the viewer. This
computer's seat is not told. Serials come from the one display counter, so a serial says whose input it was; menus,
drags, moves and activation tokens follow it. A client with windows on both sides follows the side touched last.
The keymap is sent when the viewer's focus enters a client and the local one when it leaves.

**Text.** While the viewer's keyboard is in a client, the client's text-input-v3 objects answer to the viewer
(`meta-borrow-text.c`), not to the input method of this computer. `text_input` says when a field wants text,
`text_commit`, `text_preedit` and `text_delete` bring it. The text around the cursor of a password field is not told.

**Pen.** The application sees one tablet with a pen and an eraser (`meta-borrow-pen.c`), with pressure and tilt.
An application without tablet support gets the pointer.

**New windows.** A window that a client opens within 3 s of the viewer's click, key or finger, and a new window of any
app that is activated with a token from the viewer's input (a link), comes along as a toplevel nobody asked for. A
window that was there before stays and asks for attention only; one the viewer has already gets `ask activate`.
A dialog is where its parent is.

**What may leave** (`meta-borrow-leave.c`) is decided by the process behind the client, as the kernel knows it (executable,
script of an interpreter, user service), and by its connection, never by a title or a name the client sets.

- Applications may. A client that got its connection from Mutter's service channel may when its process is an application
  of the menu: its user service or scope has the name of a desktop file that is shown, or the desktop file its window
  names starts the executable the process runs. That is Filer.
- A dialog of another client in front of a borrowed window follows it only when it is a file dialog (the client has the
  service channel's connection for file dialogs: Filer) or belongs to the same application.
- Never: what the Shell runs, `xdg-desktop-portal*`, `luma-portal*`, keyring, polkit agents, pinentry and the like
  (`askers[]`). xdg-desktop-portal-gtk shows file dialogs in the same process as its questions, so they stay, too; Luma's
  come from Filer.

A dialog that stays is shown on this computer, and the borrowed window it is in front of sends `asking 1`, then `asking 0`
when the question is gone. The Shell's own modal dialogs (the camera, for example) are no windows: Mutter does not know of them, the
Shell has to tell `luma-borrowd` itself.

**Awake.** A borrowed window keeps the viewer's screen on (`idle_inhibit`), not this computer's. Apps that ask the
session instead of the compositor (GTK's `inhibit`, portals) are not seen here; neither is sleep: `luma-borrowd`
holds logind's lock.

**Screen.** The application of a borrowed window is on none of this computer's monitors, and there may not be one.
Toolkits take a window on no `wl_output` for hidden (WebKit then stops drawing), so that client gets one more
`wl_output`, `BORROW-1`, with the viewer's scale and refresh rate (`create_output`, `set_mode`) and the size of its work
area (`set_work_area`; 1920x1080 until that comes), as long as it has a borrowed window (`meta-borrow-screen.c`). Nobody
else sees it. So `set_work_area` right after `window`.

**Places.** A dialog is in the middle of its parent, inside the viewer's work area; a menu fits around its parent in it.
When a menu closes under the pointer, the pointer is on what was below without a new `pointer_motion`.

**A move over the edge.** `global.display.cancel_window_drag()` ends the ongoing move or resize as Escape does: the window
is back in its place, size, tile or maximized state. False: nothing was moved.

**What the viewer took it gives back.** While its keys or pointer are in one window of an application, this computer's are
in none of that application's windows. When they leave, or the window, the session or `luma-borrowd` ends, the other
window that had them has them again. A finger or pen that was down lifts.

**Tests:** `mutter:borrow`. `BORROW_ENDS=1234` picks the parts of `what-ends`; `BORROW_STORM=ROUNDS:SEED` makes `storm`
longer. Both belong under AddressSanitizer too (`-Db_sanitize=address -Db_lundef=false`,
`ASAN_OPTIONS=detect_leaks=0:verify_asan_link_order=0`).

**What nobody else pays:** all hooks test `meta_borrow_active` or `window->borrow` first, both zero.

Order on the wire to `luma-borrowd`: `window`, `title`, `app_id`, `size_limits`, then per state: `surface`, `shm_buffer`
or `dmabuf_buffer`, `source`, `damage`, `attach`, `place` …, `done`.

**Copies** are written by Mutter and lent until `release_buffer`, four for a surface. They hold what is shown: cut, turned
upright, RGB, sRGB.

**DMA-BUFs** come after `accept_buffers(dmabuf)`: the client's own buffer, in the format and modifier it chose, so mapping
it is useless on most GPUs; import it (EGL, Vulkan, VA-API) on the device that `zwp_linux_dmabuf_v1` names. Its fences
have signalled: Mutter applies a client's state only after the implicit fences of the DMA-BUF or the acquire point of
linux-drm-syncobj-v1. At most two of a surface are out; a third frame waits for `release_buffer` and the newest one
goes. The client gets `wl_buffer.release` or its release point when both Mutter and the viewer are done. Turned buffers,
fractional parts, wl_drm buffers and other colour spaces come as copies all the same. After `refuse_buffer` a surface
sends copies only. For an encoder that reads with the CPU do not ask for DMA-BUFs.
