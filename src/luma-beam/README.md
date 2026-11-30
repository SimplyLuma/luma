# luma-beam

Beam (ADR-060): the protocol (`docs/beam/protocol.md`) and media pipeline.

- `crates/beam-proto`: wire format, OSP messages and the Luma extension.
- `crates/beam-transport`: the `Connection` trait and its quinn implementation.
  luma-nearbyd sessions implement the same trait.
- `crates/beam-media`: mutter and portal ScreenCast capture, VA-API / V4L2 / NVENC / software
  H.264 and HEVC, Opus, frame marks.
- `src`: sender and receiver sessions, the CLI and `luma-beam-engine`.

`/usr/libexec/luma-beam-engine` runs one cast for luma-nearbyd (`docs/beam/api.md` §6):
fd 3 is a peer-to-peer D-Bus connection on which it serves `org.projectluma.Beam1.Engine`
at `/org/projectluma/Beam1/Engine`, fd 4 the SEQPACKET engine socket (protocol.md §2.1).
A sender with `monitor` (or `window` in window mode) records it through
`org.gnome.Mutter.ScreenCast` directly, since the Shell's Beam UI already chose it; the
portal is the fallback. Extend and Stage end with `unsupported` until virtual monitor
streams keep windows hidden from capture out. `tests/engine.rs` drives two engines.

```
luma-beam probe                                    # usable encoders and decoders
luma-beam receive --sink fake --marks              # prints its certificate fingerprint
luma-beam send --to HOST:7450 --pin FINGERPRINT --source monitor --codecs hevc,h264
luma-beam send --to HOST:7450 --pin FINGERPRINT --source monitor:eDP-1  # no dialog
luma-beam bench --sink fake --size 1920x1080 --fps 60   # sender and receiver over loopback
```

`--source test` paints frame marks; a receiver started with `--marks` checks every
decoded picture and reports capture-to-decoded latency (`RESULT ...` line).
