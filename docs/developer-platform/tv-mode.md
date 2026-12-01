# TV Mode for applications

TV Mode is a posture of the Luma shell, beside desktop, tablet and phone. It
is not a separate shell, session or application catalogue, and a TV app is
not a separate app: an application gains a TV presentation and shows it while
the shell is in TV posture. The same application ID, package and data serve
every posture.

## Posture

The shell owns the setting (`luma-shell-state`, key `posture`: `automatic` or
`tv`). Turn it on with `luma-shell-statectl set posture tv` and off with
`luma-shell-statectl set posture auto`. The switch is live; nothing logs out.
A device that declares itself a television (`tv` in `/etc/luma-device-class`)
starts in TV posture while the setting is Automatic.

Posture is independent of presentation. A TV is a desktop presentation
underneath, so `AppContext.presentation`, `mobile_form_factor()` callers that
expect a computer, and width breakpoints behave as on a desktop. In TV posture
`mobile_form_factor()` is always false.

Applications ask LumaUI, never the screen size or aspect:

```python
from luma_appkit import lumaui

if lumaui.tv_posture():
    show_tv_presentation()

stop = lumaui.watch_posture(lambda tv: show_tv_presentation() if tv else show_normal())
```

An `AppWindow` carries the same fact as the `tv-posture` property:

```python
window.connect("notify::tv-posture", lambda w, _p: switch(w.tv_posture))
```

`AppContext.posture` is `"tv"` or `""` (`AppContext.tv` is the boolean). The
live value comes from the shell-state `Posture` D-Bus property through the
session context every `AppWindow` already follows. `LUMA_POSTURE=tv` forces TV
posture for tests, reviews and capture harnesses. Without the shell-state
service or schema (another distribution, a sandbox without the bus name) the
posture is never TV.

A TV is watched, not touched: while the posture is TV the session's idle
default is never (`presentation_idle_default("tv")` is 0), so the screen does
not dim or blank on its own. A delay the person chose is kept.

## What every window gets in TV posture

- The shell runs the window full screen. LumaUI drops the title row and window
  controls, and adds the `lumaui-tv` style class to the window.
- Back that nothing inside the window handled (Escape or the remote's Back key
  reaching the window itself) minimises it, which returns to the TV home's
  Apps page. A presentation with its own levels handles Back itself until it
  is at its top level. Any application, LumaUI or not, can return to the TV
  home by minimising; the TV home shows whenever no app window does.
- No hover-only affordances: TV is driven by a remote or a gamepad (arrows,
  OK, Back); see "Remotes and gamepads".
- The pointer stays out of the way: it hides the moment a remote, pad or
  keyboard key arrives and after 3 s of rest, and any motion, click or scroll
  brings it back (the Shell, through Mutter's cursor tracker; never outside TV
  posture).
- A sidebar app gets the floating island with no TV code: its sidebar lifts
  off the window edge beside the page (Up/Down in the island opens each page,
  Right steps into the page while the island stays open beside it, Back returns).
  A window showing one island and no sidebar (a welcome, an error) is drawn
  centred in the safe area. `LumaApplicationWindow` (C) and `AppWindow`
  (luma_appkit: `IslandSplitView` or a box with a `NavigationSidebar` beside an
  `Island`) do this themselves; other toolkits call
  `luma_window_set_tv_frame()` and `luma_window_set_tv_active()` (API level 9).
  A window showing its own TV presentation (`TvStage`) is left alone.

## Desktop sidebar apps: the floating island

A `LumaApplicationWindow` whose body is a `LumaNavigationSidebar` beside a
`LumaIsland` page needs no TV code (C kit, `luma-tv-frame.c`; Settings is the
first user, the `test-tv-island` "Pantry" fixture the second):

- The sidebar lifts into a floating island (bar material, radius 36, rows 68
  at 24/600, icons 30); a sidebar section becomes a hairline. Up/Down in the
  island opens each page at once; Right enters the page at its first row (the
  hero or first group, never a switch beside the title); the island stays open
  beside the page, the open page a chip (it never folds on its own); Left off
  the page's edge or Back returns to it; Back in the island minimises the
  window. A list longer than the island scrolls inside its plate and fades at
  the plate's top and bottom while more lies past them (`tv.scroll` fade_top
  each way), the plate itself whole; the remote never rests in a fade, as the
  list scrolls on so the row is whole and the next one peeks. The frame does
  this for any sidebar, a `LumaNavigationSidebar` or an app's own (told by the
  `lumaui-tv-island` class).
- The page keeps the desktop's order and draws its parts at TV size. Name them
  with `luma_ui_set_part`: `header`, `back`, `hero`, `group`, `card`, `row`,
  and for rows of choices drawn as themselves `chips` (the row's container),
  `chip` (a picture: a wallpaper) and `swatch` (a colour). libadwaita's
  preference groups, boxed lists and rows are named automatically. A lead that
  is a symbolic icon stands on the lead tile; a full-colour picture (a logo, an
  app icon) stands alone.
- The focused row is the key; dividers are straight hairlines that never touch
  it. A chip row never lights itself: the focused chip lifts with a ring.
- A page redrawn under the remote (a network list refreshing) keeps the row the
  remote was on, found by its title, and the place inside a grown row; a field
  the app focuses is left focused. OK right after the focus moved by itself
  acts on nothing.
- Back inside what a row grew (a network's actions or password) returns to the
  row first. Questions over the page are TV sheets driven by the remote, Cancel
  focused, over a dimmed page. A focused field's row lifts above the TV
  keyboard once the page has shrunk.
- The page fades out at an edge only while content continues past it
  (`tv.scroll`: fade_top at the top, fade_bottom at the bottom, eased; the
  page's and the island's fades are one implementation, `luma-tv-fade.c`).
- A page whose Back is not a visible control (up a level, end a search) gives
  the page an unfocusable `lumaui-part-back` button, never drawn; the frame
  presses it on Back. With none, Back returns to the island.
- Sandboxed apps get the room too: inside a Flatpak the room reads the
  person's wallpaper through `/run/host`, and Luma's default wallpaper (set in
  the system dconf database, which a sandbox can't read) when the person
  hasn't chosen one.

### The action bar on a TV

An app's `LumaActionCenter` attached to the page's layer host
(`luma_action_center_attach`) is the TV's action bar, with no TV code in the
app:

- It is hidden until asked for: the remote's menu key, or OK held 0.5 s on an
  item that has no menu of its own (a file in a grid, a row). A focused item
  that offers `menu.popup` keeps its own menu.
- It holds the remote while it is up, as a question over the page does. The
  remote lands on its first button, never in a field: the TV keyboard waits
  until the person chooses the search field. Enter in the field (the
  keyboard's Done) puts the bar away and the remote on the page: search takes
  you to the results.
- Back folds a grown row first, then puts the bar away; an action that has
  acted puts it away too. Either way the remote returns to the item it came
  from, which stays a chip beneath the bar while the bar acts on it; if that
  item has gone, the page takes the remote.
- It is drawn at TV size (the mockups' `.tv-ab`). A grown row of chips or
  tiles (`luma_panel_choices`, `luma_bar_tiles`) is one centred line with its
  heading first; a tile is a chip with its words and its quiet second line
  (`luma_bar_tile_set_subtitle`) side by side, dimmed while insensitive; a
  `lumaui-panel-note` label can stand in for them. A grown row of
  `luma_bar_panel_add_row` rows keeps its list.
- The app decides only what the bar holds on a TV: rebuild it with
  `luma_action_center_show_bar()` while `luma_window_get_tv_active()` is true.
  `luma_action_center_grow_panel()` called by the app (not by a bar button)
  brings the bar up with that row grown, the remote on it.

### Grids, lists, layers and panels

- A `GtkGridView` or `GtkListView` on a TV page: the focused item is the key,
  the whole item; a chosen item is a chip. The app sizes its items.
- A widget with the class `lumaui-tv-layer`, added over the window's content,
  is a full-screen layer (a guard, a viewer): it holds the remote, and Back
  presses its `lumaui-dialog-cancel` button, or reaches the layer's own key
  handler when it has none.
- `lumaui-tv-transport` is a full-screen activity's two-row transport (the
  mockups' `.tv-ab.transport`): a `.top` row (`label.title`, `label.figure`
  such as "3 of 44", `label.note`) over an `.acts` row of
  `button.lumaui-tv-transport-item` (`.lumaui-tv-transport-round` for ‹ › and
  play) with a `.rule` between groups; `.calm` hides it while it rests. It is
  never narrower than 960 units: without a track (a photograph, a file) centre
  it so it is as wide as what it holds; with a track (a film) let it fill.
- A floating panel over the dimmed screen (Info, a game's page): a
  `lumaui-tv-layer` that is also `lumaui-tv-scrim`, holding a
  `lumaui-tv-panel` (the sheet material). Its parts: `.lumaui-tv-meta`,
  `.lumaui-tv-h1`, a `.lumaui-tv-card` of `.lumaui-tv-fact` rows (a
  `label.name` and a `label.value`), `.lumaui-tv-note`, and a `.lumaui-tv-acts`
  row of `button.lumaui-tv-button` (`.go` for what OK does, in the accent).
  The app lays the panel out; the kit gives the materials.

## The TV scale

One unit for every TV length: one pixel of a 1920x1080 layout,
`lumaui.tv_unit(width, height)` = `min(width/1920, height/1080)`. Everything
is sized in units and pinned to an edge or the centre, so any screen size or
aspect ratio works. The values (safe area 96/56, the shared top bar, type,
covers, buttons, wide tiles and the well/chip/key/bar materials) live in the
`tv` block of `config/shared/design-tokens.json`. Python reads them as
`luma_appkit.lumaui_tokens.TV`; the shell as `tvTokens.js`. Use the tokens;
do not copy numbers into an application.

## TV parts

LumaUI gives every TV presentation the same parts (`luma_appkit`, API level 4),
so apps differ in what they show, not in how big a button is or how focus
moves. Build the TV presentation as a view inside the app and show it while
`tv_posture()` is true.

```python
from luma_appkit import TvStage, TvTopBar, TvTab, TvFocus, TvToast, TvIdle, add_tv_style

stage = TvStage()                                   # the unit, the materials, pinned children
bar = stage.place(TvTopBar(), **TvTopBar.PIN)       # the shared bar: same place as the TV home
add_tv_style(".my-hero { font-size: 200tv; }")      # sheets in TV units (`tv` suffix)
focus = TvFocus(stage, on_back=leave_level)         # spatial focus, OK, Back
focus.add(widget, group="days", on_activate=pick, on_focus=preview, on_key=scrub)
TvToast.show(stage, "Added Lisbon", lead="map-pin")
TvIdle(focus, seconds=20, on_idle=show_glance, on_wake=hide_glance)
```

- **TvStage**: `place(child, left=, top=, right=, bottom=, width=, height=,
  center_x=, fill=)` in TV units. `unit` follows the window; `docked` names
  what sits at the bottom edge (`"keyboard"`, `"action-bar"`) so the toast
  rises above it.
- **Sheets in TV units**: `add_tv_style(css)` takes CSS whose lengths end in
  `tv` and keeps it in pixels for the current unit. The kit's sheet defines
  type (`.tv-h1`, `.tv-h2`, `.tv-body`, `.tv-meta`, `.tv-caption`,
  `.tv-caption-meta`), materials (`.tv-well` recessed, `.tv-chip` chosen,
  `.tv-key` the focus, `.tv-bar` floating; opaque under Reduce Transparency or
  High Contrast), `.tv-btn`, `.tv-sheet`, `.tv-scrim`, `.tv-field`, `.tv-row`,
  `.tv-action` and `.tv-ring` (a ring around a recessed thing).
- **TvFocus**: one visible focus, moved to the nearest focusable in the
  pressed direction (`tv_nearest()`). The focused widget gets `tv-focus` and
  GTK focus where focusable; `TvLift` children lift. `set_group_entry()` makes
  a row land on its chosen item; `push_scope()` confines focus to a sheet and
  returns it on Back. `editable=True` items (a `TvField`'s `text`) keep typing,
  Left/Right and Backspace, so a real keyboard and the system's TV keyboard
  type straight in. A `console=True` item (a terminal) takes every key itself,
  arrows, Enter and repeats included; only Escape or Back leave it, through
  `on_back`. Back nothing takes falls through to the window (the TV home at the
  app's top level).
- **TvTopBar / TvTab**: the track of tabs and the clock, with Home's weather
  before it (weather | time, as on the TV home), read from the shell-state
  `Weather` property (`a{ss}`: value, description, title, unit) and hidden
  without a reading; the open tab is the
  key unless another tab holds the focus.
- **TvButton**: 66 tall, chip at rest, key with the focus; `danger=True`.
- **TvActionBar**: the desktop's floating action bar grown for the couch
  (`tv.action_bar`): a bar-material panel centred on the bottom safe line
  (`stage.place(bar, **TvActionBar.PIN)`), items 76 tall, quiet until the
  remote reaches one (`add_item(label, icon=, label_for=, mono=)`, registered
  with `TvFocus`), groups split by `add_divider()`. While it is placed the
  stage is docked `"action-bar"`, so a toast rises above it. An `Island`
  placed on a TV stage draws no card: it sits on the room.
  In C, `LumaTvActionBar` (`luma-tv-action-bar.h`, API level 17):
  `luma_tv_action_bar_new(label)` or `_new_transport(label)` (a full-screen
  activity's bar: `set_heading(title, icon, time, note)` over the items),
  `add_item(label, icon, label_for, mono)` returns a `GtkActionable`
  (`set_on()` for an open row or a mode), `add_divider()`, `grow()` /
  `fold()` for a row under the items. The bar pins and styles itself, with or
  without the TV frame. Back in the bar folds a grown row, then emits
  `::back`: hide the bar there. A window with no sidebar has no TV frame: on
  a TV it is a full-screen activity, black edge to edge, with the TV toast.
  Hop is the reference: Back (Escape) is the only key it takes from the
  picture and brings the transport bar; arrows move the remote pointer, OK
  is its button, Type passes every key but Back to the remote.
- **TvField**: a recessed field around a real `Gtk.Text`; `action=` labels the
  TV keyboard's action key (see "Typing").
- **TvToast**: lead, kicker, title, value, sub, tint, ms; one at a time.
- **TvIdle**: an app's idle layer after a delay without input; any key wakes
  and does nothing else; Shift+I forces it, `LUMA_TV_IDLE_MS` sets the delay;
  `hold()` keeps the app awake.

### Media parts

Apps that show records, films, games or pictures use the media parts
(`luma_appkit.tv_media`), so a cover, a play button or the backdrop is the same
in every app. They follow the unit of the `TvStage` they sit on and register
with `TvFocus` like any other part.

```python
from luma_appkit import TvCover, TvTransportButton, TvNowPlayingPill, TvProgress, TvRoom, TvSlide

room = stage.place(TvRoom(), fill=True)             # first: the item's own art, blurred, as the room
room.set_artwork(path)                              # cross-fades over 1.1 s; hues=(h1, h2, h3) without art
room.set_wallpaper()                                # or the person's desktop background (a screen without art)
cover = TvCover(shape="square", artwork=path, title="Album", subtitle="Artist")
focus.add(cover, on_activate=open_album)            # lifts 1.08, white ring on the art only
play = TvTransportButton("play", main=True, label="Play")   # round: 108 main, 84 otherwise
pill = TvNowPlayingPill()                           # what's playing, in the shared top bar
bar.end.prepend(pill)
pill.show_track("Song", "Artist", artwork, playing=True)    # None hides it
shelf = TvSlide(row, orientation=Gtk.Orientation.HORIZONTAL, clip=False)
```

- **TvCover**: square 260 (music), portrait 230 wide at 3:4 (games, film),
  landscape 400 wide at 16:9 (screenshots, episodes); `width=` for a hero or a
  page's large sleeve, `radius=` for the corner (20 by default). With the focus
  it lifts 1.08 and a 5-unit white ring hugs the art, concentric with its
  corner; the caption (`title`, `subtitle`) never carries the ring. Without
  art it draws a generated sleeve from three `hues` (`hues_for(name)` gives
  stable ones) and `name` on it. Artwork loads off the main loop.
- **TvTransportButton**: round, chip at rest and key with the focus, a filled
  Lucide transport glyph (`play`, `pause`, `skip-back`, `skip-forward`);
  `set_icon()` swaps it. Space it with the `tv.media.transport.gap` (22).
- **TvNowPlayingPill**: the sleeve, song and artist and a three-bar
  equaliser (still while paused), bar material at rest and key with the focus,
  at most 520 wide. It rides before the clock in the shared top bar on every
  page while something plays; OK on it opens the app's Now playing.
- **TvProgress**: a recessed well with a key fill (Now playing), or
  `hairline=True` for an idle view.
- **TvRoom**: the backdrop. The art is decoded small, blurred and graded once
  off the main loop and cached, then drawn as one texture; a change
  cross-fades two textures. There is no live blur, so a 4K TV on a small GPU
  stays smooth. A shade keeps the bar and text legible.
- **TvSlide**: a row or page that slides to keep the focus in view (call
  `reveal(widget)` from `TvFocus`'s change callback), only as far as needed,
  with `peek` of the next item; no scrollbars. A clipping slide clips itself
  `SLIDE_BLEED` (56) beyond its edges, so a focused cover's lift and shadow
  are never cut at the top of a page or the ends of a shelf.
- `.tv-playing` colours the playing song (its title, number, equaliser).

Values come from the `tv` block of `config/shared/design-tokens.json`
(`focus`, `sheet`, `toast`, `keyboard` layout, `idle`, `motion`, `cover`,
`button`) and its `media` fragment, `config/shared/design-tokens.d/tv-media.json`.

### App surfaces: wide tiles, shelves, grids, pages

Apps that list other apps (Depot, the TV home) or show app-shaped things use
`luma_appkit.tv_tiles` (API level 10):

```python
from luma_appkit import TvWideTile, TvShelf, TvTileGrid, TvPage, TvProgressButton, TvScreenshotViewer, TvEmptyState

tile = TvWideTile("Tide", app_id="org.projectluma.Tide", icon=gicon, meta="Installed")
shelf = TvShelf([tile, ...])                 # a row of 400-wide tiles
grid = TvTileGrid([tile, ...])               # five columns edge to edge, 52 between rows
page = TvPage(column); page.add_section(s)   # focus_changed: page.reveal(widget)
get = TvProgressButton("Get", icon="download"); get.set_progress(0.4, "Installing 40%")
TvScreenshotViewer.open(focus, paths, index)
TvEmptyState("No results", "Try a different word, or browse a category.", icon="search")
```

- **TvWideTile**: an app's 16:9 tile, from the first of: its own wide tile
  (the `<app-id>-tv` icon); a tile composed at runtime from its v4 icon with
  `tools/wide-tile.py`'s geometry (`compose_wide_tile`, cached under
  `~/.cache/luma/tv-tiles`); its icon on its brand colour; its name on a plate
  in its category's hue. The corner is a share of the tile (11.875% /
  21.111%), so art and frame agree at every size. The art lifts 1.06 with the
  white ring; the caption (name, a quiet line) never does. `tile.room` gives
  what `TvRoom` should show for it.
- **TvShelf**: slides only as far as needed to bring the focused tile in, with
  a peek of the next. **TvTileGrid**: Up and Down move by row; Up from the
  first row reaches the tabs.
- **TvPage**: the section holding the focus comes to the top (the first never
  moves), the page stops short at its end, and a section fades only once it
  has left the view. It reveals after its first layout.
- **TvProgressButton**: one suggested button for the whole install: Get, a
  fill with progress, then Open. **TvScreenshotViewer**: full screen; Left and
  Right move; Back closes and returns the focus. **TvEmptyState**: a bar card
  with the 112 tile, a 34/700 title and one sentence; optional TV buttons.
- `TvMenu.open(..., title=, first=)` drops a question as a list (the question
  on top, the focus on Cancel), as Depot's Remove asks about the app's data.

### Terminal on a TV

Terminal is the same app on a TV (`luma_terminal/tv.py`): its sessions and
shells, drawn on a `TvStage` whose room is the wallpaper (`set_wallpaper()`)
under a shade, the shared top bar with only the clock, the shell's text straight
on the room at `tv.terminal.text_size`, and a `TvActionBar` with the session
(OK lists the sessions), New session and the keys a remote lacks (esc, tab,
⌃C, ↑, ↓). The shell is a `console=True` item: the system keyboard docks for it
and the text stops above the keyboard; a keyboard plugged into the TV types
straight in. Escape or Back goes down to the bar, Up returns to the shell, Back
from the bar leaves for the TV home.

### Depot on a TV

Depot on a TV is the same Depot (`luma_depot.tv_views`, hosted by the redesign's
`DepotShell` and following the posture live): the desktop's places, in the same
order (Today, Apps, Looks, Tweaks, Library, Updates, then Search), drawn from
the same `World`, `Store` and `model.rules`, with this TV as the world's device
(its form is `tv`), so every rule filters to the TV as it filters to a phone on
a phone. Someone who knows Depot on a computer finds the same places; there are
no TV-only categories.

Depot lists only apps that run on a TV (`luma_depot.tv_facts`). Two facts per
app, from data, never from a list in code:

1. the Luma catalogue's optional `tv` field (schema 4, below);
2. the app's own TV opt-in (`X-Luma-TV`; a `tv` presentation is driven with
   the remote) and its AppStream `<control>` (`gamepad` required: needs a
   controller; `tv-remote` anywhere: works with the remote; `gamepad` alone:
   needs a controller) and `<display_length>` (a limit below a TV's 1080
   keeps it off).

An app with no TV facts is not listed. An installed app is listed in its
installed state (Open, Remove). An app that is not installed is offered on a
TV only when the catalogue carries `tv` for it (its `runs` then include `tv`)
and it has a build for this machine. Publishing `tv` for an entry turns its
download on, with no change in Depot; `tv.input` shows on its page as how it
is driven (remote, controller, keyboard).

Catalogue schema 4, optional and additive (malformed values are ignored):

```text
"tv": {"runs": true, "input": "remote", "action": "BigPicture"},  // input: remote | controller | keyboard
"keywords": ["iTunes"]                         // names people search for it by
```

Both are set in the Hub (admin, Depot > Apps: Runs on TV, its input and TV
action, and Search words), like every other listing field; the catalog and the
installer's seed are exports of it. `action` names a desktop action of the
app (Steam's `BigPicture`) that TV Mode should launch instead of the plain
app; Depots that do not know it ignore it.

## Android apps on a TV

An Android app the person installed (Android records it under its own
`/data/app`) reaches the TV home; the Android image's own apps (Calculator,
Contacts, Play services) stay in the desktop's app grid. In TV posture
Android's windows take the handheld policy a phone uses: each app fills its
own window, with no freeform title bar and no host frame, and the TV takes it
full screen with no bars reserved. Android draws at Android TV's density, 320
at 1080p (scaled with the display). Changing posture changes the policy the
next time an app opens (the readiness stamp includes it).

## Remotes and gamepads

Every controller drives TV Mode through the same keys, so an application
reads keys and never a gamepad or a remote. In TV posture one Shell service
(`src/luma-shell-presentation/tvInput.js`, rules in `tvInputModel.js`) turns
gamepads (USB, 2.4 GHz dongles, Bluetooth), TV remotes (Bluetooth and 2.4 GHz
HID remotes) and the TV's own remote over HDMI-CEC into the TV's keys before
they reach any window. `TvFocus`, the TV home and the TV keyboard need nothing
more.

| TV action | Key the app sees | Keyboard / remote | Gamepad |
|---|---|---|---|
| Move | Up, Down, Left, Right | arrows | D-pad, left stick |
| OK | Return | Return, Enter, OK, Select | the confirm face button (A) |
| Back | Escape | Escape, Back, Exit (CEC Back) | the other face button (B), Select (View/Back) |
| Menu (reserved for the action bar) | Menu | Menu, Context Menu, CEC Contents Menu | hold OK |
| Home | none: the Shell opens the TV home | Home, CEC Root Menu | Guide, or Select+Start |
| Quick panel (the system pause menu) | none: the Shell opens it | hold Home or CEC Root Menu | Start, or hold Guide |

- **Keys, not a protocol.** OK is Return, Back is Escape, Menu is the `Menu`
  keysym. Handle those and every controller works. Backspace still counts as
  Back where nothing is being typed (`TvFocus`). Home never reaches an app.
- **Gamepads.** The Shell reads pads through libmanette, which maps every pad
  it knows onto one layout. The D-pad and the left stick move; a held
  direction steps once, again after 400 ms and then every 120 ms
  (`tv.input` in `config/shared/design-tokens.json`, with the stick's
  thresholds). North, West, the shoulders, the triggers, the stick clicks and
  the right stick are not assigned yet. OK is held: Return goes down with the
  button (or the remote's OK, Select or CEC Select) and up with it, so a long
  press opens an item's menu (`TvFocus`); its key repeat is not more OKs.
  Back, Menu and the arrows are whole presses.
- **One press per hold.** A pad button that is down stays one press: a repeated
  down while it is down is dropped, and its release is held back 25 ms, so a
  bouncing contact is neither a release nor a new press. Repeats of a held key
  carry Clutter's repeat flag and only move the focus (`tvModel.repeatAllowed`);
  the TV home, the quick panel and system dialogs never act on a repeated OK or
  Back. `LUMA_TV_INPUT_DEBUG=1` in the Shell's environment logs every pad button
  and every key sent, with times.
- **A and B.** OK is the bottom face button (South: A on Xbox-style pads,
  Cross on PlayStation) or the right one (East: A on Nintendo-style pads),
  and Back is the other. The luma-shell-state key `tv-confirm-button`
  (`automatic`, `south`, `east`) chooses; `automatic` picks East for
  controllers that identify as Nintendo layout (Nintendo's own and 8BitDo in
  Switch mode by vendor, known SNES-style USB pads by vendor and product, or
  the name) and South for the rest. A pad that misreports itself (an SNES-style
  pad presenting as an Xbox 360 pad) needs the explicit choice:
  `gsettings set org.project_luma.shell-state tv-confirm-button east`. The
  change applies at once; TV Settings will offer it under Remotes.
- **Remotes.** Arrows and Enter are already TV keys. Keys that are not
  (`XF86Back`, `XF86Close`, `XF86OK`, `XF86Select`, `XF86HomePage`,
  `XF86RootMenu`, `XF86MenuKB`, `XF86ContextMenu`) are taken by the Shell and
  sent on as the TV key, so an application never sees them in TV posture.
- **HDMI-CEC.** `luma-tv-cec` (from `luma-shell-state`, started for every
  `/dev/cec*` by udev) puts the adapter on the bus as a playback device named
  Luma, with remote passthrough allowed. The kernel then answers the core CEC
  messages itself and turns the TV remote's buttons into keys on the adapter's
  `rc-cec` input device, and the mapping above applies. The TV's CEC setting
  (Anynet+, SimpLink, Bravia Sync, ...) must be on, and the TV sends its
  remote to the input it is showing.
- **Outside TV posture** nothing is translated: pads and remotes behave as on
  any desktop.

### Games read the pad themselves

A gamepad's keys go only to the Shell (the TV home, dialogs), the TV keyboard
while it is up, and applications that declare `presentation = "tv"` (built
for the remote). Every other application, a game or an emulator that
declares no TV presentation among them, gets the pad untouched and no keys
from it, as on a desktop; Home (Guide, or Select+Start) still returns to the
TV home. The pad is never grabbed: an application can always read it.

A TV application that reads the pad itself in some views (an emulator's game,
a game with a TV library) claims the pads while it does. A claiming process's
windows get no keys from a pad at all, Home included; the TV keyboard still
takes the pad while it is up:

```python
from luma_appkit import claim_gamepads

claim_gamepads(True)    # the game starts: read the pad yourself
claim_gamepads(False)   # back to the library: TV keys again
```

Underneath, for other toolkits: the session-bus service
`org.projectluma.Shell.Remote` at `/org/projectluma/Shell/Remote`, interface
`org.projectluma.Shell.Remote1`, method `ClaimGamepads(b claimed)` (the claim
covers the calling process's windows and ends with `false` or when the caller
leaves the bus; say it again if the name's owner changes) and property
`Gamepads` (as, the names of connected pads). The service exists only in TV
posture.

A game that claimed the pads keeps Start too; a held Guide still opens the
quick panel over it (its short Guide press stays the game's). Mutter's idle
time does not see a pad, so the Shell counts pad use itself: while a pad is
used (a press, a hat or a stick pushed past its press point, never a resting
stick) it taps an accelerator only the Shell holds (`XF86Launch9`, at most
every 5 s, never delivered to a window), so the screen does not dim, blank or
lock under a playing hand.

## Typing

There is one on-screen keyboard. In TV posture the shell's Keycap keyboard
(the one phones and tablets use) takes its TV form for every text field, the
shell's and every application's: docked to the bottom, the person's language
layout in an aligned grid, as Android TV and tvOS do: every key the same
size on the same 11 columns, so the remote and a gamepad's D-pad move in
straight lines (Left and Right wrap in a row, Up and Down keep their column):

```
1 2 3 4 5 6 7 8 9 0 ⌫
q w e r t y u i o p @
a s d f g h j k l _ &
z x c v b n m , . - ?
123  ⇧  [    space    ] [ Search ]
```

123 swaps the letter rows for symbols (one page, as Leanback); the
focus starts on q. Applications use ordinary text
widgets (a `TvField`'s `Gtk.Text`, a `Gtk.Entry`); there is no keyboard
widget to embed and nothing to draw.

- **It belongs to its field.** It opens when a field takes the focus (the
  remote moving onto it is the request to type) and closes when the focus
  leaves the field. Back, or Up from the top row, puts it away and leaves the
  field focused; OK on the field opens it again.
- **The remote.** While it is open the shell takes Up, Down, Left, Right, OK
  (Return, KP_Enter) and Back (Escape) from every window, so a
  `TvFocus` sees none of them and needs no grab; when it closes they reach the
  app again. Backspace and letters always go to the field.
- **A real keyboard types straight in.** The first letter typed on a real
  keyboard puts the on-screen keyboard away; Return then submits as usual.
- **The action key** sends Enter to the field (its `activate` signal, or the
  `on_activate` of a `TvFocus` editable item) and puts the keyboard away. Its
  label says what Enter does here. Set it, the one way:

  ```python
  field = TvField(placeholder=_("Add a place"), action=_("Add"))
  set_keyboard_action(entry, _("Search"))   # any Gtk widget; applies to fields inside it
  ```

  Without a label it reads Go for an address field
  (`Gtk.InputPurpose.URL`) and Done otherwise. Number, PIN and phone
  purposes get the number pads.
- **Its height.** The keyboard is 428 TV units tall and never resizes or
  slides a TV window: the app keeps its whole screen and lifts what sits at
  the bottom. A `TvStage` does this by itself: `docked` is `"keyboard"`
  while it is up, so `TvToast` rises to `toast.above_keyboard` (586) and an
  action bar should sit at `keyboard.above` (470). Anything else can follow
  it:

  ```python
  stop = watch_tv_keyboard(lambda visible, height: lift(height))   # TV units, 0 when hidden
  visible, height = tv_keyboard_state()
  ```

The contract underneath, for toolkits other than LumaUI, is the session-bus
service `org.projectluma.Shell.Keyboard` at `/org/projectluma/Shell/Keyboard`,
interface `org.projectluma.Shell.Keyboard1`: `SetActionLabel(s label)` labels
the action key for the window that has the focus (call it as a field takes
the focus, and with `""` as it leaves), and the properties `Visible` (b) and
`Height` (u, TV units) change with the keyboard. Outside TV posture the
keyboard ignores the label and never reports itself visible. The layout and
look are the `tv.keyboard` tokens; the shell side is
`patches/gnome-shell/0323-tv-keyboard.patch` with its pure rules in
`src/luma-shell-presentation/tvKeyboard.js`.

## Menus and long press

An item's menu on TV is the same command model as its desktop context menu,
never a TV copy. Pass the `CommandRegistry` you give `attach_context_menu`
(or a callable returning it) when registering the item with `TvFocus`:

```python
attach_context_menu(row, commands_for(place))                      # desktop
focus.add(tab, on_activate=open_place, menu=lambda: commands_for(place))   # TV
```

- **Hold OK** (`tv.focus.hold_ms`, 500 ms) or press **Menu** to open it. On an
  item with a menu a short press is still OK: it runs `on_activate` when OK is
  released. Everything that belongs to the press that opened a menu (its
  repeats, which a Wayland client generates while a key is held, and its
  release) is swallowed: the menu's rows act only on a new press. Items
  without a menu act on the press. When an item's menu has nothing to offer,
  holding OK or Menu shows a TV toast (`menu_empty=`, or "No options here").
- In the menu Up and Down walk the rows in order; Left and Right stay.
- `TvMenu` shows the model's visible commands, one level (commands with
  children are left out), as a floating panel in the bar material anchored
  under the item (above it when there is no room): icon, label, a tick for a
  checked command, destructive commands in the danger colour. OK runs a
  command; Back closes; either way the focus returns to the item.
- A command's `visible` and `enabled` predicates decide what TV shows, so a
  posture rule lives in the model (Weather hides Remove for your location in
  TV posture).
- `TvFocus.open_menu()` opens the focused item's menu from code;
  `TvFocus.release(keyval)` feeds a key release (tests, scripted reviews).

The hold needs a real key release: a keyboard, a remote, or a gamepad whose
OK button is sent as a press on button-down and a release on button-up.

## System dialogs

The Shell's own dialogs — Wi-Fi and VPN passwords, keyring prompts, the
administrator prompt, end session, mounts, the run dialog, portal access
prompts, anything built on `ModalDialog` — work on a TV with no TV copy of any
of them. In TV posture one adapter (`src/luma-shell-presentation/tvDialogs.js`,
rules in `tvDialogsModel.js`) takes each one as it opens and gives it back as
it closes; outside TV posture dialogs are exactly as on the desktop.

- **The look.** The card becomes the TV sheet (`tv.sheet`): 860 wide inside
  the safe area, padding 40, radius 44, the sheet material with no live blur.
  The title is 44/750, a list's heading (the sessions end session
  names) 30/700, text 26/500, small print 20/600, warnings in the danger
  colour. Rows a dialog adds after it opens are styled as they arrive. Entries are recessed fields 76 tall; buttons are TV actions 76 tall
  in a row, chips at rest. The focus is the one bright thing: the focused
  button is the key, a focused field takes the white ring (its own border,
  grown inward, so the field keeps its size and the ring's corners are
  smooth).
- **The remote.** Arrows move the focus between fields and buttons by where
  they are on screen; in a field Up and Down leave it and Left and Right move
  the cursor. OK presses the focused button, and on a field opens the TV
  keyboard again. Back cancels: the
  dialog's Escape button (Cancel, Deny, Close), or its only button. With the
  TV keyboard open, Back first puts the keyboard away.
- **A stray OK never confirms.** A dialog with nothing to type (end
  session, power off, restart, log out, a question, an access prompt) opens
  with the focus on Cancel, never on its action, even when the dialog itself
  puts its default button first. A dialog with a field opens on the field,
  where OK only opens the keyboard.
- **The focus stays in the dialog.** While a dialog holds the Shell's grab
  the focus cannot be left outside it — if anything takes it (the TV home, a
  window mapping underneath, a second prompt closing) it comes back to where
  it was — and Back acts even before it does. A pad or remote always reaches
  the dialog: under a Shell grab its keys go to the Shell whatever window has
  the focus.
- **Typing.** The first field has the focus as the dialog opens, so the TV
  keyboard opens with it; its action key is named after the dialog's default
  button (Connect, Unlock, Continue, Allow). The card rises so the keyboard
  never covers it, stopping at the top safe line.
- **Dialogs that draw their own card** (the administrator prompt) mark it
  with the dialog accessibility role; the adapter styles that card and leaves
  Escape to the dialog's own handler.

Nothing here is per dialog: a new `ModalDialog` with buttons gets all of it.
A dialog without buttons (Luma Search) keeps its own presentation.

### Status on the bar

A Shell status cell that appears while something wants attention — Connect
Sync's cloud (Needs a look), the cell for apps drawing over other apps —
sits on the TV bar left of the weather | time cluster, placed through
`TvPresentation.addStatus()` (`tv.js`, gnome-shell `0412`). Its glyph is the
weather glyph's size (30 units, 60 px at 4K), on a key of the cluster's
height that lights while the remote is on it. Right past the last tab
reaches the cells, then the cluster; Left from the cluster comes back. OK
presses the cell, which opens its own TV page. A cell with `setTvGlyph(px)`
redraws itself at that size (the overlay cell's ringed icons); otherwise
every icon in it takes it as `icon_size`. The privacy indicators (camera,
microphone, sharing) live in the desktop panel, which a TV hides.

### The login screen

A TV signs in on its own (autologin), so the login screen shows only after a
log-out or when autologin fails. GDM's greeter builds no presentation and has
no shell-state snapshot, so it cannot follow the person's TV choice; instead
`main.js` (gnome-shell `0411`) builds `TvGreeter` (`tv.js`) when the device
declares itself a television — `tv` in `/run/luma/experience` or
`/etc/luma-device-class`, the same rule as luma-shell-state's
`read_device_posture` (`tvModel.declaresTv`). The login screen keeps its own
look; the remote drives it:

- every remote and gamepad becomes the TV's keys (`tvInput.js`): arrows move
  over the user list, OK picks a user and presses a button, Back (Escape)
  takes a sign-in back to the user list, Home returns the focus to the login
  screen;
- the password field takes the TV keyboard, its action key **Sign In**;
- the greeter's own dialogs (power off, restart) take the TV sheet above;
- the pointer hides while the remote is in use (`tvPointer.js`).

A computer switched to TV Mode by its owner (posture `tv` with a desktop
device class) keeps the desktop login screen.

The administrator prompt (polkit, gnome-shell `0146`) is a `ModalDialog` that
draws its own card, so in the session it is a TV sheet like every other
system dialog: its password field opens the TV keyboard (action key Allow) and
Back cancels it.

## The quick panel

The quick panel is the TV posture of the Shell's Quick Options and
notification list (`lumaPresentation/tvQuickPanel.js`, rules in
`tvQuickPanelModel.js`, sizes `tv.quick_panel`). It is not a second control
centre: every row drives the object the desktop's Quick Options already own,
and a row whose backend is missing is not drawn.

While TV was chosen in Quick Options, **Leave TV Mode** sits in its own
section right under the toggles. OK on it closes the panel and calls the shell
state's `SetPosture('automatic')`, as Quick Options' mode picker does, so the
saved presentation (desktop, tablet or mobile) comes back unchanged. Settings
offers the same as **Turn off TV Mode**, first on its Display page in TV
posture.

- **Opening it.** A pad's Start, from any app or the TV home: the system's
  pause menu over whatever is showing (Start again closes it). On the TV
  home, Right past Search reaches the weather | time cluster at the bar's far
  right (later the user's picture); OK opens the panel. In an app, the
  shared bar's clock is the same cluster: Up off the top row reaches the bar
  (in a desktop sidebar app, Up off the page's top row or the island's first
  row), Right past the tabs the clock, OK the panel (`TvTopBar` and the C
  kit's TV frame do this; an app adds nothing). Other toolkits call
  `org.projectluma.Shell.Remote1.ShowQuickPanel()`. From anywhere, hold Home
  (a remote's Home or CEC Root Menu, a pad's Guide) for 500 ms; a short press
  still goes home (once no second press has come: "Closing apps").
- **Over an app.** The panel is drawn over the app, which stays where it is;
  closing it returns the keys to the app with its focus where it was.
- **Where.** A full-height sheet slides out from the right screen edge
  (`tv.quick_panel.sheet_width`; its 620 column ends on the side safe line),
  over a scrim, as the phone's Quick Options pull down under its status bar:
  the bar's weather | time cluster never moves, and the panel adopts it as the
  right of its header, with you (picture and name) on the left on the bar's
  line. Rows run from `list_top` to the bottom safe line, with edge fades only
  where they scroll. Closing slides the sheet out and leaves the cluster on
  the bar. A focused cluster takes the key's ink, its weather icon included.
- **Rows, top to bottom.** You, in the header (AccountsService picture and
  name; OK opens Users when Settings has it). Wi-Fi, Bluetooth and Do Not Disturb as chips
  (Left/Right between them, OK switches; on is a chip with an accent icon,
  off is recessed). Sound: the output in use over the volume (Left/Right
  steps it through the output slider; OK lists the outputs when there are
  several, named as the Sound page names them, then its playing rows: each app with a sound stream,
  named by what it plays, with its own volume: Left/Right steps it, OK plays
  or pauses, or mutes an app without a player). Notifications, newest first (OK runs the notification's default
  action, as a click on its card does) and Clear all (never a critical one).
  All Settings. Sleep (suspend where logind allows it, else the screensaver's
  blank, as on a Raspberry Pi). Power drops Restart… and Power Off…, which ask
  in the TV dialog.
- **Leaving.** Back (first folding a dropped row), Start, or Left off the island's
  edge closes it; opened from the cluster, the focus returns there. Home
  closes it and goes home.

## Closing apps

Apps on a TV are not minimised forever: the app switcher is the TV posture
of the Shell's running apps and the desktop's Quit
(`lumaPresentation/tvAppSwitcher.js`, rules in `tvAppSwitcherModel.js`, sizes
`tv.app_switcher`), as tvOS's app switcher and Google TV's recents are. There
is no second app model: the apps are `Shell.AppSystem`'s (with
`sessionApplications.js`'s D-Bus apps), newest first in Alt+Tab's order.

- **Opening it.** Press Home twice within `double_ms` (350 ms; a remote's
  Home or CEC Root Menu, a pad's Guide). A single press goes home once that
  window has passed; a held Home still opens the quick panel.
- **Where.** Over the TV home's room under a scrim, the shared bar staying
  where it always is: one row of 16:9 cards from the side safe line, each the
  app's latest window picture (a clone, as the window switcher draws it), or
  its TV tile when it has no window, with its icon and name above. The row
  scrolls only as far as the focused card and a peek of the next need.
- **The remote.** Left/Right move; OK (on release) switches to the app; Back
  returns to the app it was opened over (or stays home); Home goes home.
- **Closing.** Up on a card, a held OK (`tv.focus.hold_ms`) or Menu drops the
  card's menu above it: Close asks the app to quit exactly as the desktop's
  Quit does (`requestQuit`: the app's quit action or a close request for each
  window; an app may still ask to save). The card waits, dimmed, "Closing…";
  when the app is gone its card leaves, and the last one closes the switcher.
  An app still running after `force_after_ms` (3 s) says "Not responding" and
  its menu offers Force Close (each window's `kill()`, the desktop's Force
  Quit) and Wait. An app whose windows stop answering Mutter's ping after
  Close (`Meta.Window` `is-alive`; its main loop hangs) is ended without that
  menu or the desktop's dialog: SIGTERM 2 s after Close, each window's
  `kill()` 2 s later (`closeEscalation`, `TERMINATE_AFTER_MS`, `KILL_AFTER_MS`). An app that answers keeps its own save prompt. Close on
  a running tile does the same.
- **The TV home's tiles.** A running app's tile carries its running light: a
  short soft line under its centred name (`app_switcher.running_light_*`) that
  fades in while the app has a window and widens and brightens on the focused
  tile. Its room is always kept, so names never move. An app is running only
  while it has a window: an app loaded ahead (prepared) or a background service
  is not.
  A held OK or Menu on a running tile drops Open and Close under it; on an app
  that is not running a held OK is an ordinary OK.
- **Focus rings** on tiles, switcher cards and the search field are their own
  bordered actors, concentric with what they ring (radius plus ring width),
  never a box-shadow spread, which St draws without anti-aliasing at a rounded
  corner.
- **Home** from an app returns to the page the app was opened from (Apps, say);
  Home on the TV home goes to its first page. An app with no wide tile (an
  Android app) shows its icon at the tile's full height on the colour of the
  icon's own edge (`tvModel.edgeColour`).
- A held OK opens a menu once; the menu acts only on a new press, and a key's
  repeat never activates anything.

## Opening at once: prepared TV apps

On a TV, opening an app is a present, not a start. At sign-in in TV posture
`luma-native-app-prewarm` starts each TV app listed in
`/usr/share/luma-app-host/tv.json` (in that order, each waiting until the last
owns its bus name, while at least 2 GB is free) as
`luma-app-prepared@<app id>.service`. The app runs with `LUMA_APP_PREPARE=1`:
C apps through `libluma-app-prepare.so`, Python apps through
`luma_appkit.prepare`, which the kit installs when it is imported with that
variable. The app runs as its D-Bus service (whatever its own argv), holds
itself and runs its own `activate` once: its window is built, styled and
realized, never mapped. A launch (D-Bus Activate) then shows that window on a
new surface laid out for the output it opens on;
one that arrives while the app is still preparing is kept and shown as soon as
it is ready. A prepared app that is closed is prepared again; one already
running, or a session that is no longer a TV, is left alone. A Flatpak's data
check (`luma_appkit.migration_startup`) that fails while preparing leaves
quietly (exit 75) and shows its repair screen only to a real launch.

Nothing is needed from an app beyond the TV opt-in below and being a
`GApplication` that presents its window from `activate`. List it in `tv.json`
to have it prepared.

## Appearing on the TV home

Only applications that opt in appear on the TV home. Declare TV support in
`luma-app.toml`:

```toml
[tv]
supported = true
tile = "data/org.example.App-tv.svg"   # the 16:9 wide tile
presentation = "tv"                    # the app shows its TV presentation in TV posture
```

The shell reads applications from the same catalogue as Home and the shelf
(installed desktop entries), so the declaration is installed as three
desktop-entry keys, which `luma lint` checks against the manifest:

```ini
X-Luma-TV=true
X-Luma-TV-Tile=org.example.App-tv
X-Luma-TV-Presentation=tv
```

Install the tile as an icon named after the application ID with `-tv`
(`share/icons/hicolor/scalable/apps/org.example.App-tv.svg`), so a Flatpak
exports it like its other icons. Make it from the application's v4 icon with
the Design Center's `tools/wide-tile.py` (plate, art between plate and rim,
rim; art centred at 1.15x); its corner is a share of the tile
(rx 190 of 1600x900), and it carries its own rim.

Flatpak's export keeps only the desktop keys on its own allowlist, so the
`X-Luma-TV*` keys never reach `exports/share/applications`. For an entry with
`X-Flatpak` and no TV keys, the TV home reads them from the app's deployed
desktop file in the same installation (`/var/lib/flatpak/app/<id>/current/active/files`
or the user's), and takes the tile from that deploy's `share/luma-tv/<tile>.svg`
before the icon theme. Only those two installations and plain app IDs are read.

`presentation` names what the app shows in TV posture. `tv` means the app
follows `tv_posture()` with its own TV presentation; `fullscreen` means it has
none yet and shows its normal view full screen. No `[tv]` table, or
`supported = false`, means the app does not appear on the TV home; it still
opens normally from anywhere else.
