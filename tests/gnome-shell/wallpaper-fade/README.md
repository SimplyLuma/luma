# Wallpaper crossfade

`probe.js` changes the wallpaper once in a headless Shell and records the old
wallpaper actor's opacity at every painted frame, then fits the samples to
`EASE_OUT_QUAD` over `FADE_ANIMATION_TIME` (see the header for the fields of
`fade.json`). `run.sh` runs it in a container with the Shell installed, with
this directory at `/oracle/t`; `ORACLE_OVERLAY` loads a `js/ui/background.js`
with or without 0410 over the Shell's.

    podman run --rm -v $PWD:/oracle/t:Z -e FADE_FROM=/oracle/t/img/a.png \
      -e FADE_TO=/oracle/t/img/b.png -e ORACLE_OUT=/oracle/t/out \
      -e ORACLE_OVERLAY=/oracle/t/patched <fedora-44-shell-image> bash /oracle/t/run.sh

27 Nov 2026, Fedora 44 Shell 50.6 (its `_swapBackgroundActor` is Luma's),
llvmpipe, one 1920x1080 monitor, ember to meadow (ms after the swap):

| background.js | wallpapers | fade start | old one gone | fit spread | frames seen |
|---|---|---|---|---|---|
| stock | 1920x1080 | 0 | 1020 | 9 | 47 |
| 0410  | 1920x1080 | 20 | 1032 | 4 | 54 |
| stock | 6016x3384 | 0 | 1007 | 4 | 55 |
| 0410  | 6016x3384 | 17 | 1057 | 9 | 52 |

With a fast first draw, 0410's fade is the stock fade (same duration and
curve) one frame later. llvmpipe draws the 6K wallpaper's first frame in
about 1 ms, so the Raspberry Pi 5 case (a 930 ms first frame, no fade seen)
can't be reproduced here; on the Pi with 0410, a 20 fps capture shows the
old wallpaper held through that frame, then the whole fade.
