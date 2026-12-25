# Mutter's side

`luma-borrow-host-v1.xml` is the interface, `patches/mutter/0071-*` the implementation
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

**What nobody else pays:** all hooks test `meta_borrow_active` or `window->borrow` first, both zero.

Order on the wire to `luma-borrowd`: `window`, `title`, `app_id`, `size_limits`, then per state: `surface`, `shm_buffer`,
`damage`, `attach`, `place` …, `done`. Buffers are written by Mutter and lent until `release_buffer`, four for a surface.
