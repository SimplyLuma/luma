# Native shell pieces

Small programs that take over parts of the shell, one each. `kit/` (`luma-piece`) is what they share: drawing, text, icons, motion, the link to the shell, Wayland. `dock/` is the Dock (`/usr/libexec/luma-dock`), used when `org.project_luma.shell-state native-dock` is on.

The look comes from `config/shared/native-shell.json`; run `scripts/developer/generate-native-shell-look.py` after a change.

## The link

The shell starts a piece and holds its standard input and output: one JSON object a line, `t` says which. Lengths are logical pixels. When the shell's end closes, the piece ends; when the piece ends, the shell starts it again and tells it everything.

| To the Dock | |
|---|---|
| `look` | `scale` of the Dock's monitor, `treatment`, `rtl`, `motion`, `unpin` (the words on the unpin target, translated) |
| `items` | `apps`: `id`, `name`, `icon` (a file), `plate`, `pinned`, `movable`, `windows` (`focused`, `minimized`), `badge` (text, `true` for a dot, `null`) |
| `place` | `edge`, `anchor`, `output`, `screen` (its size), `x` `y` `w` `h` of the island on that monitor, `island` (draw it), `tail` (its end that is the shell's: the folders), `radii`, `animate`; `fit`: from an earlier day, the length is the Dock's own |
| `shown` | `shown` |
| `over` | something of the shell's is dragged over the Dock: `id`, `at` along it, `drop` |
| `focus` | `id`: the app the keys are on; keys and the screen reader are the shell's |
| `label` | `id`, `now`: no preview for this app, its label may come |
| `quiet` | a preview is up: no label |
| `launch` | `id`: its icon grows and fades |

| From the Dock | |
|---|---|
| `size` | `length` it would like, `thickness` |
| `boxes` | `boxes`: each app's place on the island |
| `ready` | the first picture is up |
| `open`, `menu`, `hover` | `id`, `box`, `how` (`click`, `middle`, `touch`; `warm`: a label was up a moment ago) |
| `hold` | a finger rested on the island beside the apps |
| `pin`, `unpin` | `id`, `pos` among the pinned apps |

Tests: `cargo test` (no display needed).
