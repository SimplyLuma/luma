# pygobject3

Fedora's pygobject3, rebuilt by `scripts/packages/build-pygobject3.sh` from the
SRPM pinned in `config/desktop/inputs.env` (desktop-components group
`pygobject3`, both architectures).

- `0001-import-asyncio-on-first-async-use.patch`: `gi._gi` imported asyncio
  at module init and the GLib and Gio overrides imported it at load time, so
  every process that imports Gio loaded asyncio and the ~45 modules behind it
  (ssl, socket, concurrent.futures, ...). The C extension now looks asyncio up
  when the first `gi.Async` is created, `get_event_loop()` returns the dummy
  loop while `gi.events` has not been imported (no GLibEventLoop can exist
  before it is), and `Gio.Application.create_asyncio_task()` imports asyncio
  itself. Code that uses asyncio behaves as before. Upstreamable.
- `0000-luma-fedora-spec.patch`: adds the patch, the `luma.N` release and a
  `%check` that must pass for the asyncio, main loop, signal and Gio override
  tests, run under `xwfb-run` before Fedora's full run (which stays non-fatal).
