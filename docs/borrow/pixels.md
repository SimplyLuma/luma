# Pixel blocks, codec 0

One zstd frame of commands over a picture of `width × height` BGRA premultiplied, blocks of 16 × 16 in rows, the last
ones cut: `u8 command, u16 blocks`. 0 skip: as in `base`. 1 move: `i16 dx, i16 dy`, copied from `base`. 2 raw: exact
pixels, row by row. 3 flat: one colour. 4 lossy: `u32 length` and a WebP picture of the run's bounding row. Blocks left after
the last command are skipped. Reading outside `base`, a run past the end or a `base` the viewer never confirmed ends
the connection. Lossy blocks are sent again as 2 when the surface rests for 150 ms; text is never sent as 4.
