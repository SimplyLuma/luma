# Pixel blocks, codec 0

What changed in a picture of `width × height`, 4 bytes a pixel, B G R A premultiplied. `src/luma-borrow/pixels` is the
encoder and the decoder, `tests/golden` its bytes. Everything is little endian.

    u8 slices                            1 to 64, at most one for 16 rows
    slices × { u32 packed, u32 photos }  bytes of each part
    slices × { packed, photos }

Slice `i` of `n` covers the rows from `B·i/n·16` to `B·(i+1)/n·16`, `B` the number of blocks of 16 rows. Slices are
independent, so that several threads can work on them. `packed` is one zstd frame that says its size:
`u32 length`, `length` bytes of commands, the rest is data for them.

The picture is cut into columns of 32 pixels, the last one narrower. The commands go through the slice column by column,
from left to right, each from the top row to the bottom. A command is `u8 kind, u16 rows` and what it needs:

| Kind | Commands | Data | Pixels |
|---|---|---|---|
| 0 skip | | | as in `base` |
| 1 move | `i16 dx, i16 dy` | | `base` at `x + dx, y + dy` |
| 2 flat | `u32` colour | | one colour |
| 3 new | | 4 bytes a pixel | exact |
| 4 delta | `i16 dx, i16 dy` | 4 bytes a pixel | data + `base` there, each byte for itself |
| 5 index | `u8 n`, `n` colours | 1 byte a pixel | from the slice's table of up to 256 colours; the `n` are added at its end first |
| 6 smooth | `u8` planes, 3 or 4 | 1 byte for each pixel and plane | G, B − G, R − G, A; each minus the mean of left and upper neighbour (top row: left, first column: upper). 3 planes: opaque |
| 7 photo | | | lossy, see below |
| 8 index | as 5 | as 5 | the table is emptied first |

**Photos.** All photo commands of a slice are one baseline JPEG, 32 wide and 8 bits, their rows below each other, each
padded to a multiple of 16. Alpha is 255. Only blocks with many colours and without a ground are sent like this, and only
while the frame would otherwise be too large, so text on a plain ground is always exact. Once the surface rests for
150 ms the host sends the lossy parts again exactly, a part at a time, as `6` or what else fits.

**Hostile input.** A command for no rows or past the end of the slice, a place outside `base`, data that is too short or
left over, a JPEG of any other shape: the connection ends. Memory and time follow the size of the picture.

**Base.** A frame the viewer has confirmed with `FrameShown`, never an older one than the frame before used. A lost or
reset frame therefore breaks nothing, and nothing is ever queued: while the line is full the host codes nothing, and then the
newest picture only.
