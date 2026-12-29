# Swapping two windows

`node model.mjs EXTENSION` checks the rules without a Shell (what a place is,
who holds it, where a window goes in it, when Super counts); the package's
`%check` runs it.

`run.sh OUTDIR [EXTENSION]` starts GNOME Shell headless with a 1920x1200 and a
2560x1440 monitor of another scale and drives real windows (GTK 3, GTK 4 and
Qt 6 on Wayland and Xwayland, Luma's terminal, an X11 window that takes whole
rows and columns, one of a fixed size, one with a minimum larger than its zone)
with a virtual pointer and keyboard. Every swap is done twice and must bring
back frame, monitor, tile and floating size exactly. The cases are the
functions of `cases` in `driver.js`; `LUMA_SWAP_ONLY=tiles,look` runs some of
them. Each case also checks that Search never opened, and the last one that the
same check sees a Super pressed by itself.

It takes about seven minutes in a Luma OS tree or in Fedora 44 with the Luma
packages, without a GPU. `LUMA_SWAP_SIDE_SCALE=2` and `LUMA_SWAP_LAYOUT_MODE=2`
cover other scales and physical pixels.
