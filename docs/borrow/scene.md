# Scene format 1

What GTK writes to the channel of `luma_scene_surface_v1` and what the scene lane carries, unchanged. GTK
writes it, `luma-borrow-view` reads it, `luma-borrowd` checks sizes only.

A packet on the channel: `u32 serial, u32 flags (1 = new history), f32 width, f32 height, u32 root, u32 count`, then
records; larger scenes use more packets with the same serial and `2 = more follows`. On the network a frame is one
zstd frame of a stream context kept for a history.

Record: `u8 kind, body`. Node ids count up from 1 in order of appearance in a history; a child is named by id and must
have a smaller one, so a scene is acyclic and at most 4096 deep. `drop` (kind 0) forgets ids up to a number.
Colours are 4 × f32, rectangles 4 × f32; NaN and infinity end the history.

| Kinds | |
|---|---|
| 0 to 15 | drop, font, glyphs outline, texture (PNG or raw, by SHA-256), texture reference |
| 16 to 63 | GSK node types by their own fixed numbers, not GSK's enum: container 16, color 17, linear gradient 18, border 19, texture 20, inset shadow 21, outset shadow 22, transform 23, opacity 24, clip 25, rounded clip 26, shadow 27, text 28, blur 29, mask 30, fill 31, stroke 32, subsurface 33 |
| other | unknown: the reader asks `Refresh`; the host sends that surface as pixels until the version changes |

A node GTK cannot encode is drawn on the host and sent as a texture. Fonts: SHA-256 of the file and face index first;
the reader answers with `Refresh` when it does not have it, then outlines are sent once.
Limits: 1,000,000 live nodes, 8192 × 8192 for a texture, 256 MiB decoded for a surface. The prototype's coder
(`codec.c`) is the starting point and measured the numbers in the design; its format is not this one yet.
