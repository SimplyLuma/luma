# gjs patches

Applied by `0000-luma-fedora-spec.patch` (to Fedora's 1.88.1-3 spec, release
`.luma.N`); built by `scripts/packages/build-gjs.sh`, with gjs's own tests.

| Patch | Origin | Why |
|---|---|---|
| 0001 | Luma, fit for upstream (MIT) | `gjs_prepare_module(uri, source)` has a module parsed in another thread before it is imported. The Shell's start has more than 200 modules to parse (patches/gnome-shell 0490). The result is used once and only for exactly the same source, an error included; nothing is stored. Without a call gjs does what it did. Tests: `/gjs/prepare-module/*`. |
| 0002 | Luma, fit for upstream | `gjs_dumpstack()` without a context aborted the program (`0 - 2` in an unsigned length). |

The Shell looks the function up at run time, so an image with Fedora's gjs still
starts: drop this package, or rebase it later, without touching the Shell.
