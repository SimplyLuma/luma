---
title: Documentation changelog
summary: Dated changes to the Luma developer documentation that affect what you build, and the platform release each one describes.
order: 99
section: Overview
---

# Documentation changelog

Changes to these docs that affect what you build, newest first. Platform API
changes name the platform version they apply to.

## December 30, 2026: typing goes on through a change of layout

**Changed**

- `WidthWatch` (C `LumaWidthWatch`) runs its handlers so that the widget with
  the focus keeps it, with its cursor and selection, also when the new shape
  gives it another parent. An `AdwBreakpoint` no longer takes the focus. A
  redraw of your own that moves an editor can use
  `luma_ui_keep_focus()` (Python `luma_appkit.structure_adapt.keep_focus`).
- `ListFirst` stays on the page when the window becomes phone-width while
  someone types in it.

## December 10, 2026: full screen is the whole screen

**Added**

- [Full screen](kit/windows-and-islands.md#full-screen):
  `AppWindow.set_immersive()` (C `luma_application_window_set_immersive()`,
  LumaUI API level 28, C level 21) takes the whole screen in every
  presentation with one call. On a tablet or phone, edge swipes show the bars
  for a few seconds.

**Changed**

- On a tablet or phone, only a window's own request makes it full screen. The
  shell maximizes every other window. A full-screen window no longer keeps the
  tablet or phone frame and safe areas.
- `fullscreen-mobile` is the shell's placement, not full screen: call
  `set_immersive(True)` for a video or a game.
- On a Luma version whose shell makes every tablet window full screen, the
  frame and its safe areas stay: the toolkit asks the shell
  (`client-fullscreen`, C `luma_context_get_client_fullscreen()`, Python
  `AppContext.client_fullscreen`), not the version.
- The Tablet frame's panes begin 44 px below the top, where the status strip
  ends, instead of 52 px.

## December 10, 2026: Connect Sync for apps

**Added**

- [Connect Sync for apps](platform/connect-sync.md): an app's own records and
  assets on every device of the person's account, through the
  `org.projectluma.portal.Sync` portal, with `LumaSync-1`, the `luma-sync` Rust
  crate and the D-Bus reference. Apps need Luma's approval, and accounts need
  approval for Sync.
- The `classes` zone option is refused with `NotSupported` until class-limited
  zones exist.

## December 7, 2026: the lasso picks up pictures

**Added**

- `InkCanvas.set_pickables(obj)`, `picked`, `has_selection`: the lasso selects
  the app's own things on the sheet (pictures, recordings) with the ink, and
  moves, resizes or deletes them through `obj` (`LUMAUI_API_LEVEL` 27).

## December 7, 2026: placed text blocks

**Added**

- `DocumentBlockLayout.set_places({line: (left, right, above)})`: transient
  margins and space above for text blocks placed on a sheet
  (`LUMAUI_API_LEVEL` 26).

## December 7, 2026: app steps in ink undo

**Added**

- `InkHistory.record(undo, redo)`: a step the app made outside the layer's
  items (a layout change that re-anchored ink) undoes and redoes with the
  strokes around it (`LUMAUI_API_LEVEL` 25).

## December 7, 2026: page layouts for handwriting

**Added**

- `InkLayer.set_view(layout=, paper=, size=)` with `view_at` (the latest
  choice wins in a merge) and `DocumentBlockLayout.set_breaks({line: px})`,
  transient space above paragraphs for paged views (`LUMAUI_API_LEVEL` 24).

## December 7, 2026: editing handwriting

**Added**

- `InkCanvas` lasso selection (move, resize, delete), held-stroke shape snap
  and the `shapes` tool, `set_eraser()`; `InkLayer.move()`; `MarkupTools`
  `swatch`, `text_ink`, `options` and `on_option`, `ERASER_MODES`, and the
  handwriting tools in `MARKUP_TOOLS` (`LUMAUI_API_LEVEL` 23).

## December 7, 2026: handwriting ink

**Added**

- `InkCanvas`, `InkLayer`, `InkHistory`, `Stroke`, `StrokeBuilder`: pressure
  strokes with pen, pencil and highlighter, stroke and partial erasing, undo,
  and the ink layer format apps store and sync (`LUMAUI_API_LEVEL` 22).

## December 7, 2026: one markup tool row

**Added**

- `MarkupTools`, `MarkupTool`, `MARKUP_TOOLS`, `MARKUP_INKS`, `MARKUP_WIDTHS`:
  the markup and drawing tool row with its Color and width menu, shared by
  Viewer and Notes (`LUMAUI_API_LEVEL` 21).

## November 25, 2026: editors that work on content in place

**Added**

- `ActionEditor(target=)` and C `luma_action_editor_set_target()`: the
  widget an action bar editor works on in place, such as a photo being
  edited. A press or Esc on it is part of the edit and does not fold the
  editor (platform 0.1.0-1.luma.157, C `LUMA_UI_API_LEVEL` 13,
  `LUMAUI_API_LEVEL` 16).

**Changed**

- Light dismiss no longer consumes the press that folds a grown action bar:
  the press reaches what is under it, so a drag that starts there works.

## November 23, 2026: windows and documents that come back

**Added**

- [LumaUI in C](kit/lumaui-c.md#windows-and-documents-that-come-back):
  `LumaRestore` and `luma_window_set_restore_key()` give an app its
  documents, views and unsaved text back when its windows are restored after
  a restart or continued on another device; Python `luma_appkit.restore`
  with `AppWindow.restore_key`, `save_state()`, `restore_state()` and
  `documents()` (platform 0.1.0-1.luma.153, C `LUMA_UI_API_LEVEL` 12,
  `LUMAUI_API_LEVEL` 15).

## November 21, 2026: windows hidden from screen capture

**Added**

- [LumaUI in C](kit/lumaui-c.md#windows-hidden-from-screen-capture):
  `luma_window_set_hidden_from_capture()` keeps a window out of screen
  shares and screenshots of the screen while it stays on screen; Python
  `AppWindow.set_hidden_from_capture()` (platform 0.1.0-1.luma.152, C
  `LUMA_UI_API_LEVEL` 11, `LUMAUI_API_LEVEL` 14).

## November 19, 2026: windows that keep their shape

**Added**

- [LumaUI in C](kit/lumaui-c.md#windows-that-keep-their-shape):
  `luma_window_set_aspect_ratio()` keeps a game or video window at a fixed
  shape, live while it is resized (platform 0.1.0-1.luma.132, C
  `LUMA_UI_API_LEVEL` 10).

## October 8, 2026: the alpha

Luma alpha was released on October 7, 2026. The docs describe Luma Developer
Platform **0.1.0 (preview)** as it ships in the alpha.

**Changed**

- Publishing: the developer program, app ID registration, release submission,
  tester lists and suggesting an app are not open yet, and the publishing pages
  now say so.
- [Runtimes and distributions](platform/runtimes-and-distributions.md): the
  Luma remote carries `org.projectluma.Platform//44`, `org.projectluma.Sdk//44`,
  their Locale and GL extensions, the `org.projectluma.Platform.Office`
  extension and Luma’s own apps, most of them on `beta`, for `x86_64` only.
- The Flatpak manifest `luma new` writes builds the platform from a source
  repository that is not publicly reachable. Switch it to the Luma runtime and
  remove that module, as
  [project layout](getting-started/project-layout.md#flatpak-manifest) shows.
- [The stack](platform/the-stack.md): on Luma, Luma’s builds of GTK 4 and
  libadwaita still add parts of the Luma look to GTK apps that do not use
  LumaUI. Do not depend on that styling.

**Known issues**

- The SDK’s project template does not use LumaUI’s `AppWindow` or the Luma
  runtime.
- The Python and C presentation contexts disagree about tablet input. Set
  `LUMA_INPUT_MODE` if you depend on it.

## September 29, 2026: LumaUI

**Changed**

- The toolkit is called **LumaUI** throughout. LumaUI is Luma’s own layer on
  GTK 4, not a fork of GTK, and it draws the whole visible Luma app: the frame,
  title row, identity, window controls, islands and every component.
- LumaUI’s Python package is still imported as `luma_appkit`. Its reference is
  now titled [LumaUI Python reference](kit/appkit-reference.md) at the same
  address.
- [Bringing an existing GTK app](getting-started/existing-gtk-apps.md)
  describes moving onto LumaUI instead of opt-in style classes.
- The signed Luma remote is live, with `org.projectluma.Platform//44`,
  `org.projectluma.Sdk//44` and Luma’s apps on the `beta` branch, for `x86_64`
  only. Install commands and per-app `.flatpakref` addresses were updated.
- Languages: Python and C are supported, and C++ apps use `LumaUI-1` directly.
  Other languages work only through GObject introspection.
- Menus: `Menu(registry, keep_parent=True)` is the menu for a
  `Gtk.MenuButton`, and the identity menu shows check marks, descriptions and
  submenus.
- Typography points to LumaUI’s type roles. `LUMAUI_API_LEVEL` is 2.
- The dialog, motion and color guidance points to LumaUI parts and tokens
  instead of libadwaita widgets and colors.

## September 17, 2026: unread badges

Describes Luma Developer Platform **0.1.0 (preview)**.

**Added**

- Kit: [background agents](kit/background-agents.md#unread-badges): the
  standard `badge` value for an app’s unread badge on its dock icon, and
  `Agent.set_badge`, `BADGE_VALUE` and `BADGE_DOT` in `luma_appkit.background`.

## September 15, 2026: waking for alarms

Describes `luma-background` 0.1.0.

**Added**

- Kit: [background agents](kit/background-agents.md): autostart entries
  while the agent is managed (`X-Luma-Background-Agent`), and
  `org.projectluma.BackgroundWake1` for waking a suspended computer for an
  alarm.

## September 15, 2026: background agents

Describes Luma Developer Platform **0.1.0 (preview)** and `luma-background`
0.1.0.

**Added**

- Kit: [background agents](kit/background-agents.md), the contract for keeping
  an app working with its windows closed: the `[background]` table, categories
  and defaults, `luma_appkit.background`, `LumaBackgroundAgent`, the
  `org.projectluma.Background1` and `org.projectluma.BackgroundAgent1` D-Bus
  interfaces, and how the Background portal reaches the same decisions.
- `luma-app.toml`: the `[background]` table and its `luma lint` rules.
- Permissions and privacy: background activity.

## September 15, 2026: first publication

First publication of the developer documentation, describing Luma Developer
Platform **0.1.0 (preview)** and Depot publishing.

**Added**

- Overview: building for Luma, Depot tiers and how publishing works.
- Getting started: installing the SDK, a first app in Python, a first app in C
  with `LumaUI-1`, project layout, the `luma-app.toml` reference, and bringing
  an existing GTK app.
- Platform: the stack, and runtimes, distributions and architectures.
- Kit: overview, Python reference, `LumaUI-1` reference, windows and
  islands, commands and menus, semantics and actions, adaptive layouts, and the
  `luma` command.
- Design guidelines: principles, windows and islands, typography, color, spacing
  and sizing, icons, motion, accessibility, and writing style.
- Permissions and privacy, including the Depot permission vocabulary.
- Publishing: the developer program, app IDs and namespaces, metainfo and
  screenshots, submitting a release, the Depot Review Guidelines, updates and
  permission changes, ratings and reviews, Open in Depot links, and suggesting a
  Listed app.
- Knowledge base: FAQ and troubleshooting.
