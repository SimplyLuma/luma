# Luma shell presentation

Native GNOME Shell (St/Clutter) sources for the Luma presentations, copied
into the Shell's JS resource under `ui/lumaPresentation/` by
`patches/gnome-shell/0000-luma-fedora-spec.patch` and registered by the
series. `presentation.js` follows the shell-state service
(`org.project_luma.ShellState1`) and owns the Desktop, Tablet and Mobile
presentations; it never decides policy itself.

## Tablet beside another display

`displays.js` (rules in `displaysModel.js`) runs while Tablet has a second
display (`split`). The built-in panel is the tablet; every other display is a
Desktop one and its windows are ordinary windows:

- a window is managed (maximized, pairs, Grid, Home) only while it is on the
  tablet, and is adopted or released when it moves between displays;
- an app started from the tablet's Home, dock or library opens on the tablet;
  anything else opens on the display last in use;
- an unplugged display's windows become apps of the tablet, and return to
  their place when the same display (EDID, then connector) comes back;
- the Desktop displays' connectors go to the state service
  (`ReportDesktopOutputs`), which publishes `DesktopOutputs`; the Settings
  portal carries them as `desktop-outputs`, and LumaUI gives a window on one
  of them the Desktop form.

What each screen shows, by the keyboard cover (Automatic) or the choice in
Quick Options:

| | Tablet's screen | Other display |
|---|---|---|
| Cover off or folded back; Tablet chosen | Tablet | desktop windows |
| Cover on; Desktop chosen | Desktop | Desktop |
| Mirrored | the form above | the same picture |
| Tablet's screen off | | the one form: Desktop with the cover on, else Tablet |

Putting the cover on turns the tablet's apps into windows on its own screen
and leaves the other display's windows where they are; taking it off makes the
windows on the tablet's screen apps again. An app that opened on the tablet
gets the size of a new window there. A display that came and went under the
lock screen is arranged when it unlocks.

With one display, and in the other presentations, none of it runs. Tested by
`tests/gnome-shell/presentation/tablet-displays.js`.

## TV posture

`tv.js` is the shell's TV presentation. `presentation.js` activates it when
the snapshot's `posture.effective` is `tv` (`luma-shell-statectl set posture
tv`) and the handheld machinery stays on Desktop underneath. While active it
owns the screen:

- the TV home: the desktop wallpaper through the Shell's own
  `BackgroundManager` (ui/background.js), so a new or synced wallpaper
  crossfades in exactly as on the desktop and phone, blurred by one
  `Shell.BlurEffect` (cached; redrawn only while the wallpaper changes) and
  dimmed with `scripts/developer/render-tv-backdrop.sh`'s recipe (Reduce
  Transparency makes the materials opaque), the shared top
  bar (Home · Apps · Search in a recessed track, weather | time on the right,
  96 in, 56 down, 74 tall), the greeting on Home, the Apps grid and Search;
- the Apps grid lists applications whose desktop entry says `X-Luma-TV=true`,
  from the same catalogue Home uses (`Shell.AppSystem`), each drawn with its
  `X-Luma-TV-Tile` icon (a 16:9 wide tile) and nothing hard-coded;
- the remote: arrows move (spatial, `tvModel.nearest`), moving along the bar
  opens the page, Down enters the content, Up from its first row returns to
  the open tab, OK opens, Back steps out to the bar and then to Home; Super
  and the overview's gestures go Home;
- windows: every application window is maximized as it maps; minimising
  the last one (LumaUI does that for an unhandled Back) returns to Apps;
  windows open before TV are minimised on entry and restored on exit;
- no Dash, panel, quick settings, overview or sticky stack.

Every length is a TV unit from `tvTokens.js` (generated from the `tv` block of
`config/shared/design-tokens.json`), one pixel of a 1920x1080 layout scaled by
`min(width/1920, height/1080)`, so any screen size or aspect works.
`tvModel.js` holds the pure rules (opt-in, search, the tile grid, spatial
focus, remote keys) and is tested by `tests/shell-surfaces/tv-model.mjs`.
