# Borrow

An app runs on one of a person's computers (the *host*) and is shown as a real window on another (the
*viewer*). `borrow` is the internal name; the words people see are in one place,
`org.projectluma.Borrow1` returns states and reasons only, never sentences.

| File | What it fixes |
|---|---|
| `wire.md`, `src/luma-borrow/proto` | Between two `luma-borrowd`: messages, lanes, limits, flow control. The crate is the definition; `proto/tests/golden` are its bytes |
| `mutter.md`, `src/luma-borrow/protocols/luma-borrow-host-v1.xml` | Between Mutter and `luma-borrowd` on the host |
| `pixels.md`, `src/luma-borrow/pixels` | The pixel lane's bytes and their C library |
| `view.md` | Between `luma-borrowd` and `luma-borrow-view` on the viewer |
| `scene.md`, `luma-scene-v1.xml` | Between GTK and Mutter, and the scene bytes to the viewer |
| `luma-surface-environment-v1.xml` | Between Mutter and LumaUI: form, touch, safe areas, dark, text size |
| `shell.md` | Between `luma-borrowd` and the Shell: which window is borrowed, what a session looks like, which windows can leave |
| `dbus.md`, `dbus/org.projectluma.Borrow1.xml` | Between `luma-borrowd` and Shell, Hop, Glide, Settings, Depot |

## Layout

    src/luma-borrow/proto        crate luma-borrow-proto: types, encoder, decoder, fake peer. No dependencies
    src/luma-borrow/daemon       crate luma-borrowd (stream C)
    src/luma-borrow/view         luma-borrow-view, C, a plain Wayland client (stream E)
    src/luma-borrow/pixels       pixel codec 0, C library and Rust crate for its encoder (stream E)
    src/luma-borrow/protocols    Wayland protocols; Mutter, GTK and LumaUI builds copy them, pinned by checksum
    src/luma-borrow/dbus, fakes  D-Bus interface and the service fake
    patches/mutter               0071 compositor side (stream A)
    patches/gtk4                 scene encoder (stream B)
    patches/gnome-shell          edge, tab, placeholder, menu (stream D)

## Packages, both CPUs

| Package | From | Notes |
|---|---|---|
| `luma-borrow` | `packaging/rpm/luma-borrow.spec`, x86_64 and aarch64 | `/usr/libexec/luma-borrowd` mode 2755 group `luma-borrow` (sysusers, no members), `/usr/libexec/luma-borrow-view`, user unit, D-Bus service. Vendored crates and offline build as `luma-hop-net.spec` |
| `mutter`, `gtk4`, `gnome-shell`, `gnome-control-center` | patches as today | Must work with `luma-borrow` absent |

`luma-borrow-proto` builds nowhere on its own; `%check` of `luma-borrow` runs its tests and fuzz.

## Switch

`/usr/lib/luma/features.d/borrow` exists: the feature is released. Until then nothing is offered: the user
unit has `ConditionPathExists=` on it, so `luma-borrowd` does not run, `org.projectluma.Borrow1` has no
owner, and Shell, Hop, Glide, Settings and Depot show nothing when the name has no owner or `Available` is
false. For development: `/etc/luma/features.d/borrow` counts as well. A person's own switch, "Allow my
devices to borrow", is `luma-borrowd`'s setting and comes after it.

## Working alone

| Stream | The others are |
|---|---|
| A Mutter | `mutter:borrow` test: its client plays the app, a second person's window and `luma-borrowd` |
| B GTK, viewer | `luma-borrow-fake host SOCKET` for the control lane; `LUMA_SCENE_TEST_CHANNEL=FD` makes GTK treat that fd as the `start` channel |
| C `luma-borrowd` | `luma-borrow-fake host` and `viewer`; Mutter from stream A headless with `--unsafe-mode` |
| D Shell, Hop, Glide, Settings, Depot | `fakes/borrow-service.py` |
| E Pixels, video | golden files and pictures; the lane types of the crate |

    cargo test                                    # in src/luma-borrow/proto
    LUMA_BORROW_WRITE_GOLDEN=1 cargo test         # only for a new version
    LUMA_BORROW_FUZZ=50000000 cargo test --release fuzz
