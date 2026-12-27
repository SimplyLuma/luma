# luma-thumbnails

`org.projectluma.Thumbnails1` on the session bus: `Create(uri, content type,
modified, pixels)` answers when the file's picture is in the session's cache
(`$XDG_CACHE_HOME/thumbnails`, the freedesktop.org thumbnail specification), or
with `Error.Failed` (noted until the file changes), `Error.NotSupported` or
`Error.Busy` (still being written). LumaFiles (`src/luma-platform/files`) looks
in the cache first and asks only for what is missing.

- Started by the bus with the first request; leaves after 20 seconds of nothing.
- Opens no file itself. One process per picture runs the format's thumbnailer
  through gnome-desktop's sandbox (bubblewrap, seccomp, no network, `/usr` and
  the one file, both read only).
- That process has its own control group: 640 MB or an eighth of the memory,
  no swap, and 15 seconds. Two at a time, one on computers with few cores.
- The newest request goes first; a caller that leaves takes its requests along.
