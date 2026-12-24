# callaudiod patches

Applied by `0000-luma-fedora-spec.patch` (to Fedora's 0.1.99-3 spec, release
`.luma.N`); built by `scripts/packages/build-callaudiod.sh`.

| Patch | Origin | Why |
|---|---|---|
| 0001 | Upstream `fe87a9267f1e` (after 0.1.99, never released) | `init_sink_info()` read `info->active_port->name`. PulseAudio leaves `active_port` null when a sink lists ports and none is active, which is what the Pixel 9's sound card reports at start: SIGSEGV at every boot, and calls had no speaker, earpiece or mute control. |
| 0002 | Luma; upstream no longer takes changes | The same null pointer when the speaker or the mode is switched, a card without an active profile, and a sound server without a name. Adds `tests/test-cad-pulse.c`, run in `%check`: without 0001 and 0002 the `/no-active-port/` tests crash; the `/active-port/` tests (routing of a sink with an active port, as on the Fairphone 6) pass either way. |

Upstream is deprecated in favour of WirePlumber's own call routing; drop this
package once the phone applications no longer use its D-Bus interface.
