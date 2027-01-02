# GNOME Shell downstream

Project Luma builds the Fedora 44 `gnome-shell-50.3-1.fc44` source package
with isolated, ordered downstream patches. GNOME Shell remains GPL-2.0-or-later and
retains its upstream name, source history, and About/diagnostic identity.

`0001-luma-panel-layout.patch` changes the normal user session only:

- the date menu is the first actor in the left panel box;
- the Activities actor is absent from the panel while the Super key and native
  overview remain unchanged;
- the label renders locale-aware time first, followed by the optional weekday
  and date, and continues to honor 12/24-hour, seconds, weekday, and date keys.
- the time and date are separate semantic labels with an explicit 9px spacer;
- the normal light-session panel uses Luma's 34px translucent material,
  hairline, typography, tray pill states, and compositor background blur;
- unread notifications use a numeric gold badge instead of a symbolic dot.

Shell's compositor blur supports radius and brightness but not CSS
`saturate(1.4)`, so saturation is intentionally omitted. The panel is
rectangular and therefore does not expose the rounded-clip limitation that
applies to the dock.

`0002-prairie-login-lock.patch` implements the Prairie Daybreak GDM and unlock
surface in GNOME Shell source. It shares native clock and power-button
components, reshapes the existing authentication prompt without replacing its
GDM verifier, uses a compiled vector resource for the exact stacked Daybreak
gradients, and leaves the centered authentication stack directly on that ground
without a surrounding card, border, or shadow. GDM and unlock session modes
deliberately have no panel actors. Single-user greeters proceed directly to the
named user's focused password prompt; Enter and the inline submit button retain
the same authentication action, password reveal remains native, and failures
remain inline without field motion.

`0003-luma-desktop-first-session.patch` separates overview availability from
the initial session presentation. A normal login completes Shell's required
startup preparation at final desktop geometry and opacity, without invoking
either the overview animation or the scale-and-fade path reserved for modes
that have no overview. The Super key, three-finger gesture, overview, app grid,
search, and workspace model remain fully available after login.

`0004-prairie-login-spinner-row.patch` separates authentication progress from
the submit glyph. `0006-prairie-auth-entry-and-progress.patch` completes that
work by reserving an inline progress slot immediately to the right of Submit,
so authentication never moves or replaces the control. The same patch makes
the Prairie unlock surface credential-first at construction time and disables
the obsolete curtain swipe state; it does not synthesize an input gesture.

The earlier spinner patch keeps the submit arrow in its native
button and gives authentication progress a dedicated, height-reserved row below
the credential field. It reuses GNOME Shell's existing spinner and verifier
state, so progress no longer overlays the button and the prompt does not jump
when verification starts or stops.

`0005-prairie-application-shortcuts.patch` connects Filer's registered-
application drags to two native Shell destinations. The existing Dash drop
contract continues to own favorites ordering and persistence, so a dock drop
uses the same application ID and `AppFavorites` path as an app-grid drop. A
desktop drop creates one user-owned symbolic link in the XDG Desktop directory
to the registered desktop entry, then renders those links as native Shell
actors below windows. The bridge accepts calls only from the
`org.gnome.Nautilus` session-bus owner, validates every application through
`Shell.AppSystem`, relies on Mutter's standard
`application/x-rootwindow-drop` Wayland contract, and never edits packaged
desktop files or populates the desktop at login.
The Shell side retains a validated Dash destination while the pointer crosses
that Dash's own temporary insertion placeholder, but only inside the same
actor subtree; leaving the dock clears it, preserving normal cancellation.
External application drags also enter and leave GNOME's native item-drag
lifecycle. This ensures every Dash instance, including the always-visible
dock, removes its insertion actor after either a drop or cancellation instead
of retaining an inert blank slot.
While that actor expands, Shell retains the open gap until the pointer crosses
its visual boundary. External application drags select the nearest insertion
boundary rather than GNOME's left-biased floor bucket, and clamp the result to
the real first and last dock gaps. The calculation uses the icon box's origin,
matching Xdnd's target actor.
For external drags, leaving the dock is determined from the pointer's stage
coordinates against the live icon-box bounds rather than the identity of the
actor under it. The centered dock can therefore move around a stationary
pointer while opening a slot without falsely treating that layout movement as
a pointer exit and collapsing the slot.
The stored drop destination uses the same live bounds fallback when Clutter
repicks a stationary pointer onto the dock background. Visual insertion and
the target later committed by `acceptDrop()` therefore cannot diverge.

`0007-luma-handheld-posture.patch` adds a runtime presentation posture without
forking Shell. Only a device image that declares `LUMA_DEVICE_CLASS=handheld`
and is currently using a portrait primary monitor receives a 64px top safe
area, 60px panel touch targets, 24px status glyphs, a center exclusion band for
the camera cutout, and zero-delay high-contrast OSK pressed feedback. Rotating
to a landscape primary display or docking to a landscape external display
returns the same running Shell to the existing 34px desktop panel geometry.

`0009-luma-notification-system.patch` moves the native notification presenter
from the superseded clock-relative center rule to a focused-monitor,
work-area-aware bottom-right surface with a 14px inset, seven-second ordinary
timeout, horizontal edge motion, Figtree, and Luma light/dark/high-contrast
materials. The existing Shell source and message list remain the one desktop
record/action/close-reason authority. The date-menu indicator is the compact
waiting beacon and remains visible during Do Not Disturb because DND suppresses
interruption, not history. This intentionally supersedes the
`Clutter.ActorAlign.CENTER` line in `0001`; no runtime override competes.

`0010-luma-notification-lifecycle-stack.patch` completes the desktop delivery
contract in the same native presenter. It retains up to twenty queued records,
renders no more than three simultaneous interactive banners, pauses each
secondary timeout for hover or keyboard focus, and records the shared
Queued/Arriving/Waiting/Seen/Acted/Dismissed/Expired/Replaced lifecycle. A
banner becoming visible is deliberately not acknowledgement: ordinary
non-transient cards return to Waiting after seven seconds, while mapping the
native message list is the point that marks them Seen. Replacement IDs,
actions, close reasons, DND, fullscreen policy, and source ownership remain
GNOME Shell's existing paths.

`0011-luma-search-window-view.patch` lifts Search out of Overview into a native
modal Beam that consumes the shared `org.projectluma.Search1` service. Bare
Super toggles Search using Mutter's solo-overlay-key signal, Escape and the
scrim dismiss it, and the upstream results presentation retains keyboard and
assistive-technology behavior. The same patch presents Overview as **Window
View**: window previews, workspaces, gestures, and compositor integration stay
native, while the Search field, Dash, and application grid are not presented
in that surface. The hot corner and explicit `<Super>w` binding open Window View.
The normal Applications binding opens the retained upstream app grid as a
separately named **Applications** surface. Window View gestures stop at the
window-picker state, so the app grid is not a hidden second page of Window View.

`0012-luma-search-beam-native-providers.patch` is the desktop correctness and
presentation follow-up. It keeps the standalone Beam and Window View split, but
routes the desktop presenter through GNOME Shell's existing
`SearchResultsView`, application catalog, SearchProvider2 discovery,
cancellation, metadata, and activation paths. This restores the exact mature
Activity View search behavior while the shared broker remains the handheld
client boundary. The patch also makes the modal container transparent, renders
the field and result list as separate 620px islands, and adds the compact
Figtree result-row, semantic kind, focus, hover, selected, empty, and no-result
states from the approved Beam study. Desktop/mobile broker parity remains an
explicit convergence gate rather than a completed claim.

`0013-luma-search-beam-layout-polish.patch` fixes the physical desktop review
findings without forking the search engine. It establishes the Beam field's
stable work-area anchor before its first allocation, keeps that anchor fixed
while provider content changes height, sizes the compact viewport in whole
result-row increments without provider separators or a fade gutter, and forces every
compact provider result—including application-owned result objects—through
the same bounded row renderer while retaining the provider-owned activation
delegate, prevents compact search actors from expanding to the monitor height,
and disables the generic dialog offscreen texture that
clipped island shadows. Search runs in the shell's Overview action mode so a
second Super press closes it, while the visible `esc` affordance is also an
accessible close button. Activity View keeps its upstream grid presentation.

`0000-luma-fedora-spec.patch` gives the package a Luma release and registers
the source patches. The build script verifies the archived Fedora source RPM
before applying them.

`0050-luma-status-island-material-owner.patch` corrects the separate Shelf
status island at its real actor boundary. The Quick Settings/status actor is
the `luma-shelf-material` itself, not an inner status child, so the patch names
its co-located material, status, and effective-treatment roles explicitly for
Light, Dark, Frost, and Glass. Connected mode continues to clear that actor and
paint only the one outer Shelf material.

`0022-luma-context-menu.patch` — applied on the shell train
(`work/shell-menu-contract`, after 0021, the shelf dock-width fix), where it is
declared as Patch1021 at release 1.luma.80. It is kept here so the one-kit
line carries the whole contract; this line's shell series does not apply it.

`0131-luma-shelf-surface-placement.patch` gives every surface opened from the
shelf one placement rule: Quick Options (from the status controls or the
clock), dock tooltips, dock menus, window previews, the Well's popover and item
menus, the live island's options, and Beam. `SHELF_SURFACE_GAP` (8 logical
pixels, `shelfMetrics.js`) is the only gap; `shelfSurfacePlacement()` puts the
surface that far beyond the desktop-facing edge of the painted island holding
the control that opened it, centred on the control, or aligned with the
island's edge when centring would cross the 14px inset. `lumaShelfSurface.js`
finds the island and is the one entry point. BoxPointer menus from an island
carry `luma-shelf-surface` (no beak) and are placed from their allocated size;
the 0062 `Math.max` override, the tooltip `-y-offset: 16px` and the menus'
`-boxpointer-gap: 8px` are removed. `tests/gnome-shell/shelf-surface-placement.js`
checks the rule at package build.

`0132-luma-beam-level-indicator.patch` presents GNOME's on-screen display as
Beam, Luma's volume and brightness level indicator. `OsdWindowManager` and its
`show`/`showOne`/`showAll` callers are unchanged. The 236 x 48 capsule uses the
Quick Options surface tokens for Light, Dark, Frost and Glass, fills to the
level (stopping at full width when over-amplified while the number shows the
real value), is placed by the shelf surface rule against the status island or
centred 8px inside the shelf's work-area edge where no shelf is shown, never
shows over Quick Options, honours reduced motion, and announces its value
politely to screen readers. Glyph geometry is Lucide (ISC, `LUCIDE-ICONS` in
the source register).

`0133-luma-silent-volume-change.patch` removes the `audio-volume-change`
sound the volume slider played. gnome-settings-daemon patch 0001 removes the
volume keys' sound and `luma-sound-theme` disables the event as a backstop.

`0135-luma-dock-items-settle-when-views-change.patch` fixes dock icons left a
few pixels wide after login on a multi-display, mixed-scale machine. A dock
item eases in from scale 0; the Shelf's monitors-changed sync removes and
re-adds its islands, which stops that ease unfinished, and the item kept the
partial scale. A stopped entrance now settles at full size and opacity, and a
stopped exit still destroys the item. `tests/gnome-shell/dock-entrance/`
reproduces it.

`0136-luma-dock-previews-resize-and-context-menu.patch`:
- Closing a window from the dock preview eases the preview to the remaining cards on one timeline, centred on its icon and `SHELF_SURFACE_GAP` from the island on every frame; with reduced motion the change is instant. Closing the last window closes the preview.
- The dock's context menu is titled with the app's name as a heading. It is grouped as `docs/design/context-menu-contract.md` groups: windows (two or more), app actions, how it starts, system actions. Rules appear only between groups.
- The menu gains an **Open at Login** switch backed by luma-background's login items (interface version 2). When an app's login start is its background agent, that switch is the agent's decision and "Run in the Background" is not shown twice.
- Evidence harness: `tests/gnome-shell/beam-shelf/dock94.js`.

`0137-luma-dock-menu-title-in-app-case.patch` titles the dock menu with the app's name in its own case ("Discord"), 13px at weight 700 — a step above the rows — in the rows' own ink for the surface it is drawn on, instead of the uppercase section heading. The menu contract has no separate title style.

`0138-luma-system-indicators-in-the-well.patch` moves GNOME's screen sharing, screencast, casting, dwell click, accessibility and keyboard indicators from the secondary island into the Well. Their own actors move, so clicks and menus still work. It also shows GNOME's recording mark (a recording remote-access handle) there, named for screen readers. `tests/gnome-shell/beam-shelf/share.js` exercises it with a PipeWire session.

`0139-luma-screenshot-shortcuts.patch` makes Ctrl+Shift+1 to 4 the only screenshot shortcuts:
- Ctrl+Shift+1: the tool as last used.
- Ctrl+Shift+2: the focused window.
- Ctrl+Shift+3: the new `show-screenshot-ui-area`, which opens straight in Selection mode.
- Ctrl+Shift+4: screen recording.

The Print-key defaults are removed. `luma-screenshot-shortcuts-migrate.service` (user, once) resets a person's keys that still hold GNOME's old defaults or the staging values; any other shortcut is kept. `tests/gnome-shell/screenshot-shortcuts-migrate.js` tests the migration at package build.

`0141-luma-beam-island-corners-and-slider.patch`:
- Beam uses the shelf islands' radius, `SHELF_ISLAND_RADIUS` (15, new in `shelfMetrics.js` and now also used by the islands).
- Beam is a slider. A press sets the level, a drag follows the pointer, scrolling steps it by 2%, and the volume glyph toggles mute. The level is written through Quick Options' own objects: the output stream slider, with its over-amplification limit, and the brightness manager's scale.
- Hover and dragging hold the 1.5 s hide timer.
- Beam never takes keyboard focus. It is exposed as an ATK slider.
- Evidence harness: `tests/gnome-shell/beam-shelf/beamslider.js`.

`0142-luma-capture-screenshot-tool.patch` replaces GNOME's screenshot panel with Capture (`js/ui/lumaCapture.js`, `data/theme/luma-capture.css`):
- One bar with Close, three screenshot modes (entire screen, a window, a selection), two recording modes (entire screen, a selection), Options and a labelled Capture/Record button, on the Quick Options surface in every appearance mode. `placeShelfBar` and `placeFromShelfBar` in `lumaShelfSurface.js` place the bar `SHELF_SURFACE_GAP` beyond the dock island (or `SHELF_INSET` above the work area with the dock at a side), and the Options menu, tooltips, recording pill and thumbnail from it.
- The selection opens empty and is drawn by dragging; choosing a selection mode draws the last selection (Remember Last Selection) or a default box. It has a dashed outline, eight handles, a size label in physical pixels, a 24 × 24 minimum, and a double click takes it. Windows stay in place: the one under the pointer gets an accent outline and wash, and a click takes it.
- Ctrl+Shift+1 opens the tool in its last mode with nothing selected, Ctrl+Shift+2 (`screenshot-window`) opens window mode waiting for a pick instead of capturing the focused window, Ctrl+Shift+3 opens selection mode, Ctrl+Shift+4 opens recording mode or stops a recording.
- Options: Save to (Pictures and Videos keep their Screenshots and Screencasts folders; Desktop; Clipboard for screenshots; another folder through the portal's file chooser), a 5 or 10 second timer with a countdown over the live screen, Show Floating Thumbnail, Remember Last Selection, Show Pointer. Every choice is in `org.project_luma.capture` (gnome-shell-common). Messages and Record Sound are not offered: GNOME 50.3's recorder captures video only.
- Files are "Screenshot YYYY-MM-DD at HH.MM.SS.png" and "Recording YYYY-MM-DD at HH.MM.SS.webm". A floating thumbnail replaces the screenshot and screencast notifications, and clicking it opens the file; failures still notify. A recording shows a pill with the time and Stop where the bar was, and GNOME's screen recording indicator no longer appears. Escape, the pill's Stop and Ctrl+Shift+4 stop it.
- The bar, menu, pill, countdown, flash, thumbnail and a recording's outline are drawn only in the screen's own paint, never in a screenshot or recording: those paint the stage without a redraw clip.
- Evidence harness: `tests/gnome-shell/capture/`.

`0143-luma-window-motion-to-dock-icon.patch` (`js/ui/lumaWindowMotion.js`, `js/ui/lumaWindowPath.js`):
- Minimize draws a window into its app's dock icon in 320 ms, and restore draws it back out. The icon is the dash's `getShelfIconGeometry`, then the dock island's centre, then the middle of the shelf edge on the window's monitor. The path follows the dock's edge: the window narrows along the shelf first and then pours into the icon.
- An app launched from an icon (dock or search results, through `AppIcon.activate`) grows its first normal window out of that icon in 280 ms. The launch is kept for 8 s and used once. Other windows grow from 94%. Close settles to 95% and fades in place in 180 ms.
- Only the window actor's scale, translation and opacity change, on one Clutter timeline. A restore that interrupts a minimize (or the reverse) turns around from where it was. Reduced motion completes at once, and the slow-down factor applies.
- `WindowManager.revealWindow(actor)` plays the opening for a window that was held hidden until placed.
- Unit test at package build: `tests/gnome-shell/window-motion.js`. Evidence harness: `tests/gnome-shell/beam-shelf/motion.js`, `matrix101.sh`.

`0144-luma-capture-thumbnail-drag.patch` let the Capture thumbnail be dragged into apps through a helper window laid over it. 0484 replaces the helper: the Shell starts the drag itself. Evidence harness: the `drag` case in `tests/gnome-shell/capture/` (GTK 4 on Wayland and Xwayland, Chromium on Wayland and X11, Files).

`0145-luma-now-playing-island-stays-whole.patch` (`js/ui/lumaMediaIslandGuard.js`):
- The now-playing island's show and hide end in a known state however they stop: a show cut short by anything but a hide still leaves the island opaque at its natural size, and a hide cut short by anything but a show still hides it. A stopped title or artwork fade leaves it opaque.
- A guard checks the island about a second after it last changed with nothing animating. If it is still translucent, held narrower than its content, has its controls hidden or squeezed out, or its title button is insensitive, the guard restores it. It logs one journal line starting "Luma shelf: the now-playing island was left" with each part's opacity, size against natural size, style classes, pseudo-classes, the title font, and the last show/hide and fade with what stopped them. The line is written at most once a minute; the times in between are counted.
- Evidence harness: `tests/gnome-shell/now-playing-island/` (`guard.js`, `beforeafter.js`, `media.js`, `chrome-mpris.py`).

`0147-luma-dock-unread-badges.patch` (`js/ui/lumaDockBadges.js`, `js/ui/lumaDockBadgeModel.js`):
- Ember unread badges on dock icons: a 15px count pill (99+ past 99) or a 9px dot, ringed in the shelf's own surface colour, top right of the icon at every dock edge. It lives inside the icon beside the masked artwork, so it rides hover, press, drag and the launch zoom and never changes the dock's layout; the dock viewport clips along the shelf only when the dock scrolls.
- Counts come from the standard `badge` value of an app's background agent (only agents that declare it; never started to read it), then from `com.canonical.Unity.LauncherEntry` (a Flatpak sender may badge only itself). `org.gnome.shell dock-badges-disabled-apps` turns an app's badge off.
- Owner questions are one-line switches in `lumaDockBadgeModel.js`: `BADGE_FILL`, `NOTIFICATION_COUNT_FALLBACK` (off), `URGENT_WINDOWS_DOT` (off).
- Tests: `tests/gnome-shell/dock-badges.js` in the verify block; evidence harness `tests/gnome-shell/dock-badges/`.

`0148-luma-dock-badge-deeper-ember.patch`: the badge fill becomes `#c24a0b` (owner, 2026-09-17), 4.91:1 with white against `#f26a1b`'s 3.06:1, which failed WCAG AA at 9.5px. Nothing else changes, and `tests/gnome-shell/dock-badges.js` now fails if white on the fill drops below 4.5:1. `tests/gnome-shell/dock-badges/flatpak-proxy.sh` records what a Flatpak app may do with `com.canonical.Unity.LauncherEntry`: with no extra D-Bus permissions it may emit `Update` through its proxy (which is all a badge needs) and may not own `com.canonical.Unity`, so no Flatpak permission is widened for badges.

`0149-luma-screen-sharing-picker.patch`: Share, the screen sharing picker, with the violet sharing edge and the Stop pill. `lumaShare.js` and `luma-share.css` draw the card in the authentication prompt's language (0146) over live previews of every window and screen; `luma-portal` answers `org.freedesktop.impl.portal.ScreenCast` and asks the Shell for the choice over `org.projectluma.Shell.ScreenShare`, then creates the stream through Mutter itself. ADR-041 records the decision. Window previews are the dock's own renderer (0117), now exported instead of copied; a screen preview clones `global.window_group`, so no preview can contain the picker. The edge and the pill are `CaptureHidden` actors (0142), so they never appear in the stream, and the pill sits in the shelf surface slot through `placeShelfBar` (0131). `messageTray` holds banners while sharing and shows them after Stop; the Well's sharing mark (0138) stands down while the pill is up. Owner questions are one-line switches at the top of `lumaShare.js`: `KEEP_WELL_MARK_WHILE_SHARING` (false), `PILL_VISIBLE_MS` (0, always), `OFFER_CHOOSE_ON_SCREEN` (false). The card carries the ink ledger (0150) for its own stylesheet: frost and glass are smoked veils with white ink, and the Share button and Stop pill keep a light plate on hover; `data/theme/verify-treatment-ink.py` passes on it, and 0149 and 0150 touch no file in common. A second pointer click on the chosen preview shares (no button-press handler); Space only selects and Enter shares. Tested end to end in a headless session through the real portal stack by `tests/gnome-shell/screen-sharing/` (54 checks, light and dark, 100% and 200%), which caught four bugs now fixed here: the screen edge's violet was drawn by the CaptureHidden actor itself and so reached every screen stream (it is now a child), `addTopChrome` threw on an input-region parameter this Shell rejects so a shared screen had no edge or pill, the title was not balanced, and tiles were sized before they were on the stage. Tests: `tests/gnome-shell/screen-sharing.js` in the verify block (52 assertions against the packaged module and stylesheet, including that no button-press override returns), and `tests/luma-portal/test_screencast.py` in the portal's `%check`.

`0151-luma-well-glyphs-and-hover-rhythm.patch`:
- Every glyph in the status row is drawn at the system indicators' 14px and in the surface's ink: Luma's own Well items, an application's tray icon and an extension's indicator. No full-colour logos in this row (owner, 2026-09-17).
- `Well._normaliseExtensionIcons` takes the theme's symbolic variant of an adopted icon where there is one; otherwise the icon keeps its own shape, holes included, through the `luma-well-silhouette` shader the Well's own items already use, inked from the actor's own foreground colour. It runs again on every Well rebuild, so an icon the application swaps is caught.
- An icon with no transparency has no shape, so its silhouette is a filled block. It is inked all the same: a third party's colour is outside the ink ledger's guarantee and can land on the surface's own luminance, where an icon shadow cannot save it — measured at 1.00:1 on light and dark, which carry no icon shadow, and 1.03:1 to 1.24:1 on the smoked treatments (ink agent, 2026-09-17). `_hasShape` measures the icon file's transparent fraction (a shape needs more than 4% clear) only so the Shell can say once in the journal which application sends one.
- A silhouetted glyph is inside the ledger's guarantee: `.luma-well-glyph` carries geometry only, so the shader inks it from `.luma-well-item`, which is the ledger's `ink` in all four modes.
- Measured for the worst case, a filled block of ink on veil plus recess, at 100%, 125% and 200% over six backdrops with the shadow discounted: 9.53:1 on light, 10.88:1 on dark, 8.93:1 on frost and 8.09:1 on glass, against a 3:1 threshold for a glyph (ink agent, 2026-09-17). The gate discounts the shadow entirely, so a block and a stroke of the same ink on the same surface measure the same; shape only changes how much the shadow would have added. That is also why the shadow could not rescue a colour block whose raw number was 1.00:1.
- The Well's items, an extension's indicator, the clock and Quick Options share one highlight box: 28 high, radius 8, 7px of air around a lone glyph and 8px beside text, inset 3px inside the Well's recess and 4px inside the island. The hit target keeps its full height. Pressed is the same box in the pressed fill. The dock's tiles keep their own language, where the artwork lifts and nothing is drawn behind it.
- Hover and pressed fills are the ink ledger's `hover` and `press`, per appearance mode (light and dark 0.06 and 0.09, frost and glass 0.07 and 0.11), replacing the older per-widget fills. The Well's recess keeps no pair of its own: the veil under it carries the headroom. No ink, shadow, veil or recess value changes here, and `tests/unit/lumaSurfaceInk.js` gates every state stack at %check.
- A dock tile still has no fill in any state: its artwork lifts instead, which is the dock's own language.
- The status cluster's hover wash is an actor, so it composites over a button that already carries a fill. `['press', 'hover']` is added to `STACKS` in `tests/unit/lumaSurfaceInk.js` so the gate measures that combination; every other target presents one fill at a time, because a rule replaces a fill rather than stacking it.
- A 1px ink rim around a full-colour logo was measured as the alternative and rejected (ink agent, 2026-09-17): a logical 1px rim fails light mode at 100% (2.53:1 to 2.69:1 against 3.0) because one device pixel dilutes to half coverage on a half-pixel boundary, and a physical 1px rim fails at every scale for the same reason. A 2px logical rim passes with room (worst 6.69:1) but leaves a 10px core inside the 14px box, which no brand logo survives. If brand colour in this row is ever wanted, the answer is a larger glyph box, which is row geometry and a spec question, not an ink one.
- Focus on the shelf is drawn only during keyboard navigation (`js/ui/lumaFocusVisible.js`), as :focus-visible works on the web. St marks a widget :focus whenever it holds key focus, and a menu returns key focus to its button when it closes, so after a click on Quick Options, the calendar or a menu the status island stayed ringed (`.luma-status-cluster:focus`, a 2px #91b6d2 ring) and a dock icon kept a blue glow around its artwork. Key focus is unchanged; inside the shelf the :focus pseudo-class is added after a navigation key (Tab, arrows, Home, End, Page keys, F10) and removed by the next click or touch. The status grid mirrors the drawn :focus rather than held key focus (`panel.js`). What is drawn is a 2px ring in the treatment's ink; the old pale blue ring measured 1.9:1 on light paper. After a keyboard close (Escape), focus returns to its button and is ringed on purpose, so a keyboard user can see where they are.
- The now-playing island never highlights as a whole: its artwork and title raise the player and paint nothing on hover or press. Only its controls, and a Live Extension's actions on the live island, take a hover and a press, now in the ledger's fills. Before, they carried per-widget values from before the ledger (0.14 white on glass, 0.10 on frost, 0.07 dark on light), with a generic `rgba(127,127,127,0.2)` grey wash underneath. An engaged call control keeps its red.
- An island that is one action highlights edge to edge (`ShelfIsland.setBody`): the beacon (a notification) and the live island (a Live Extension) wash the whole material at its radius, as an inset shadow over the veil, in the ledger's hover and press, and show keyboard focus as a ring on the same edge; buttons inside highlight on top. The body button itself paints nothing on the shelf. Before, only that inner button painted, inset by the island's padding, and the light stylesheet (light, frost, glass) gave a Live Extension a `rgba(255,255,255,0.92)` hover and a blue `rgba(72,120,184,0.14)` press that the shelf never overrode. The now-playing island is several controls and takes no island wash. `['hover','hover']` and `['hover','press']` join the ledger gate's stacks; a press on an inner button does not press the island, so two presses never stack.
- Evidence harness: `tests/gnome-shell/well-rhythm/` (`well.js`, `focus.js`, `islands.js`, `matrix.sh`).

`0155-luma-quiet-filled-controls.patch` (`js/ui/lumaControlInk.js`, `data/theme/luma-controls.css`): Quick Options' filled controls follow ADR-043. Every on state (an on tile's icon plate, a checked pill, a keyboard-brightness step) takes the one `state` slate with `stateInk` on it; slider handles are a `knob` disc ringed in `knobRing`; chevrons take no plate, only a hairline; Notifications and Calendar are quiet buttons from the ledger. `CONTROL_INK` carries the app kit's values. `data/theme/verify-treatment-ink.py` reads both ledgers and fails the build if `luma-controls.css` spends a colour its mode does not name, if a fill or ring drops below 3:1 or a glyph below 4.5:1, or if the notification island's hover and press leave the ledger or its ink drops below 4.5:1 in any hover or press stack.

`0154-luma-screenshots-match-blurred-surfaces.patch` makes screenshots show frost and glass surfaces as the screen does. `ShellBlurEffect`'s background mode, painting off stage (a screenshot or recording), assumed scale 1 at the stage origin; it now reads the scale and origin from the capture framebuffer's viewport and never copies from outside that framebuffer. Area screenshots through D-Bus (and the colour picker) paint the whole stage and keep the rectangle, so a blurred surface on the edge has its whole backdrop. Evidence harness: the `blur` case and `blurcheck.sh` in `tests/gnome-shell/capture/`.

`0156-luma-capture-hidden-backgrounds.patch`: a privacy fix for Capture. `CaptureHidden` (0142) keeps an actor's children and content out of screenshots, recordings and screen shares, but Clutter paints an actor's own background, border and effects around `paint()`, so the countdown's dark disc and backdrop blur and the flash's white went into every recording or share running during a timed screenshot (76 of 178 frames carried the disc, 12 the flash). The disc, its blur and the flash's white are now children of their `CaptureHidden`, and a comment on `CaptureHidden` states the rule for anything added later. Nothing changes on screen. Evidence: `tests/gnome-shell/capture/eval.js` and `hiddencheck.py`; the verify block checks the packaged module.

`0157-luma-frost-and-glass-menus-follow-the-ink.patch`: popup menus under frost and glass (the desktop menu, the dock and Well menus, the calendar) take the same smoked veils as Quick Options, with 0150's white ink and shadow, the ledger's smoked hover and pressed fills, and white separators, headings and sub-menus, in both variant sheets. They had kept 0045's light frosted veils with dark ink, so the inherited ink shadow smeared their text and white-inked labels vanished. Found by the .112 integration renders.

`0158-luma-live-islands-survive-appearance-changes.patch`: 0151 inked a Well glyph by connecting `style-changed` on it, which a plain Clutter tray actor (a pixmap or XEmbed icon) does not have; a tray icon recreated on a theme change threw on every shelf rebuild, before `_adoptPanelActors` put the live and now-playing islands back, so they vanished on Dark to Light. A plain actor now inks from its nearest St ancestor, a failing adoption is logged and skipped, and the light live-island subtitle ink goes to 66% (5.2:1). `tests/gnome-shell/live-modes/` switches Dark, Light, Frost, Glass, Dark with a Live Extension, a playing tab and a self-replacing pixmap tray icon, and asserts both islands are on the stage, sized and readable in each mode.

`0159-luma-detail-header-glyph-in-light.patch`: a Quick Options detail's header glyph is the detail's ink whether its toggle is on or off; upstream's `.active` rule painted it white for an accent disc Luma does not draw, so in light it vanished on the white detail (Wi-Fi, Bluetooth, Tiling and every other detail with its toggle on). The light detail subtitle ink moves to #6b7076 (5.0:1). `tests/gnome-shell/quick-details/` opens every detail in all four modes, toggle off and on, and asserts the header glyph (>= 3:1) and header text (>= 4.5:1).

`0160-luma-notifications-live-in-the-shelf.patch`: notifications live in the shelf (owner, 2026-09-18). The resting-notification beacon becomes the notifications island, the last island of the row after Quick Options, which it pushes towards the dock; ordinary notifications no longer show a banner. It shows the newest (mark, title, first body line, count pill), opens it on click, opens the 0116 stack from the count, offers up to two actions and a dismiss button on hover or focus, dismisses on a swipe (72 px) or fling (24 px at 0.5 px/ms) to the right or Delete, and leaves with the last one. It grows in from the row's end in 200 ms while the other islands slide aside, and only fades with reduced motion. Urgent notifications and calls keep a card, above the island. The shelf keeps its islands by ADR-044 id (`Shelf.getIsland(id)`, `island.islandId`, actor name `lumaShelfIsland-<id>`). It also makes a shelf sync requested inside a sync wait for the running one and empties the row from a copy: a nested sync had aborted the Shell in `clutter_actor_remove_all_children` (reproduced with a player playing at startup). `tests/gnome-shell/notification-island/` renders 0, 1 and 3 notifications in all four modes and the arrival frames, and exercises hover, dismiss, count, swipe, fling, click, urgent and reduced motion.

`0161-luma-quick-options-highlights-as-one.patch`: no segment of the Quick Options island (Well items and extension indicators, status icons, clock) paints a fill or ring of its own; the shelf washes the whole island on hover, presses it while one of its menus is open and rings the whole island for keyboard focus. Also fixes a blank symbolic extension glyph in the Well (its gicon was cleared after its name was set). `tests/gnome-shell/island-segments/` checks every segment at rest, hovered and focused in all four modes.

`0162-luma-capture-thumbnail-throw-menu-keys.patch`: menu and keys of the screenshot thumbnail (its rule for a throw is replaced by 0484). A right-click, Shift+F10 or Menu opens Open, Open With (default first, Other Application… via the portal), Copy, Copy File, Show in Filer, Rename… (in place) and Move to Trash (with an Undo pill for six seconds); the thumbnail stays while its menu is open. Delete trashes, Escape dismisses, Enter opens. `tests/gnome-shell/capture-thumbnail/` drives each of these with a virtual pointer and keyboard.

`0163-luma-sticky-dock-only-with-sticky-notes.patch`: the sticky note stack (0078, 0079) is built only while Sticky Notes is installed (its desktop entry is known, or `org.projectluma.StickyNotes` is activatable), rechecked on `installed-changed` and added or removed live; without it there is no dead "+" rail and nothing is logged as an error. `tests/gnome-shell/sticky-dock/` starts without the app, installs and removes its desktop entry, then a D-Bus service file alone.

`0164-luma-quick-options-match-the-design.patch`: Quick Options matches the Design Center again. Two shapes: Wi-Fi, Bluetooth and any other connection are 64px cards; every other switch is a 44px pill (icon and one word, no status line) in a three-column grid ordered Tiling, Location, Warm light, Airplane mode ("Airplane"), Keyboard, Cast, then GNOME's other switches. `QuickSettingsLayout` counts six units (card 3, pill 2, level 6) and never leaves a hole: two pills on a last row take half the width each, one pill or a lone card the whole width. An on pill takes the design's tinted wash (no longer 0155's filled slab); a pill with a menu toggles and opens its menu from a boxless chevron inside its trailing edge (26px of layout, 32px hit area through `QuickDisclosureButton`'s pick overhang). Cards and levels share one 30px raised disclosure with a filled chevron (`luma-disclosure-{down,up}-symbolic`). Volume reads "48% · <output>", every level keeps the disclosure's slot, and the microphone row (GNOME's rule: only while an app records) sits under it. Detail sheets move from the overlay into the grid: in flow under their owner's row, one at a time, drawn with their owner as one shape by `QuickSheetFrame` (`-luma-sheet-fill`, `-luma-sheet-line`, `-luma-sheet-radius`), titled in sentence case with a muted count and no icon, listing `QuickSheetRow` choices (two lines, whole-row button, raised fill and dot for the current one) and ending in plain settings links. The Notifications and Calendar buttons and the background-apps row are no longer shown; the background-apps indicator still runs. Cast shows only with a network or a known screen. `tests/gnome-shell/quick-details/` asserts every sheet is in flow, joins its owner, repeats no icon and keeps its title and count at 4.5:1 in all four modes.
`0167-luma-movable-shelf-islands.patch`: movable shelf islands (ADR-044). Any island (dock, live, media, notifications, Well, Quick Options, clock) is held still for 400 ms, or chosen from the Shelf menu (right-click: Arrange Islands…, Reset Island Layout, Shelf Settings…), or moved with Ctrl+Alt(+Shift)+arrow, and dropped on any edge or corner, free or attached to another group. The shelf becomes a controller over groups of attached islands, one tracked chrome actor per group, placed by the pure model `shelfArrangement.js` (zones, band solver, status fusion, drop targets, keyboard steps, announcements, struts, displays); arrange mode lives in `shelfArrange.js`. The arrangement is the shell-state key `shelf-arrangement` (luma-shell-state 1.luma.27); empty is today's layout, and a spanning shelf of separate islands is drawn as two groups (dock at the start, the rest at the end), exactly as before. One strut per occupied edge per monitor; bands stay reserved while their island is hidden; struts never move during a drag. Surfaces, the notification tray and banners follow each island's own edge. `tests/gnome-shell/shelf-arrangement.js` (gjs, run in %check verification) covers the model; `tests/gnome-shell/shelf-arrange/` drives the owner's scenarios, every island to every zone, attach and detach, struts and Tiling Shell, keyboard, the menu, the tray, a restart, two monitors, four modes and drag cost in the headless oracle.

`0170-luma-frost-and-glass-are-one-light-material.patch`: frost and glass are one light material, with application windows (owner, 2026-09-18: "dash is dark? and titlebars are not frost"). SURFACE_INK's frost and glass entries are light veils (frost islands rgba(246,247,249,.80), menus and sheets .88; glass .62 and .80) with ink one step deeper than paper's, and `LIGHT_FAMILY` names light, frost and glass. Every stylesheet rule for `luma-surface-light` also names frost and glass with the translucent veils swapped in, the smoked frost/glass colours of 0150, 0157, 0164 and 0167 are gone, menus, the beam and the prompt/share/capture cards take the veils, the notification Sass maps are regenerated, the status cluster and Well take the light recess, and the Shell loads its light variant sheet for frost and glass. Blur: frost radius 38 saturation 1.6, glass 18 and 1.35. `tests/unit/lumaSurfaceInk.js` measures every veil, ink and state stack over black, mid grey and white; `verify-treatment-ink.py` refuses near-white ink on the light family.

`0171-luma-dash-islands-on-every-edge-and-every-setting.patch`: the owner's feedback on movable islands. Shared monitor edges take islands, reserved through Mutter 0016's `meta_display_set_monitor_edge_reservation()` (closed as before without it). A drop goes to the zone the pointer is in, else the zone nearest the island's centre, and the ghost is a preview group of the island's real length in its target form. Islands attach or sit at start/centre/end unless `shelf-free-placement` (shell-state 1.luma.28) is on. Zones are drawn at a distance weight (22% at rest) and each edge has a faint line that steps aside around placeholders, groups and the ghost. Arranging shows a ghost live-extensions slot. Use islands off + span draws one bar, Float outer edges moves and squares the band ends, Protrude keeps the windows' padding, `shelf-reserve-work-area` and Position are honoured. Side-edge forms for media, live and the clock. The Dash menu is a kit menu reading "Dash Settings…". `tests/gnome-shell/shelf-arrange/` adds edges3, tiling3, targeting, weights, ghostlive, settings, menus and look.

`0172-luma-dash-islands-as-arranged.patch`: the owner's findings on .118 (ADR-044). Ships the `luma-live-extensions-symbolic` glyph 0171 named. Centred groups stay on the centre line (the dock shrinks both sides first); start/end reach the true ends (side bands stop at a corner only when a top/bottom band is there); hidden islands take no length and hold no edge, with arrange-mode ghosts for hidden live extensions and notifications and a `LUMA_SHELF_RESERVATIONS` journal field per change; the live and media islands are one family in one slot; attach/apart with a dead zone and hysteresis, measured against the layout at drag start; free placement exact with 12 px soft snaps and no zone grid; Use islands off draws one full-length bar per edge laid out by the band solver (all four edges alike); one 2 px full-height divider token. .120: empty edges reserve nothing (no margin strut or work-area inset unless Reserve work area is off); a click on the notifications island toggles the drawer, and the drawer and urgent cards open beside the island on any edge, moving in from it. Tests: owner, matrix, family, retile, notifplace, asarranged. .121: every edge's ends reach the corner unless a top or bottom group sits at that end (or a bar, which runs its edge); without islands adjacent bars meet as one L with no rim across the joint; the group handle is a 48 by 22 target that says what it does, and Quick Options, the clock and the status icons move together (Shift takes one out); arrange mode shows only the Live extensions and Notifications placeholders, always in their slot; empty items take no length, spacing or divider and grow in when they show; hovering the notifications island only changes its look; the drop index follows the pointer against the islands' midpoints; Tiling Shell's panel button never joins the Dash; the Dash announces work-area changes (`work-area-changing`, `Main.shelf.workAreaMotion`) and `Main.wm.lumaGlideFrame` moves a window in one glide. `Main.shelf.reservedMargins(monitor)` says how much of each edge's reservation is the margin a window keeps from an island, so Tiling Shell can make every gap the same. Tests: round121, livetile, tiles, gaps.

`0176-luma-dock-folders-glyph.patch`: ships `luma-dock-folders-symbolic`, the glyph arrange mode names for the folders island (0172). A folder with its tab and flap line, same 24-unit grid and outlined 2-unit strokes as the other island glyphs. Shell .141.

`0277-login-surfaces-and-dock-battery-percentage.patch` connects the custom dock status cells to the existing battery percentage presentation and measures their text in all dock orientations. Removes the login power separator gap and uses one solid login card surface.

`0278-brightness-one-percent-and-idle-input.patch` uses 100 brightness steps where the backlight supports them, keeps coarser hardware steps, and clears idle dimming for explicit brightness key input. Existing ALL action-mode bindings and hardware state remain authoritative across lock/unlock.

`0290-compact-login-action-bar.patch` gives narrow native GDM/unlock surfaces a
centered clock and password action bar while retaining the real verifier.
`0291-shared-handheld-startup-and-input.patch` starts the existing shared Home on
handheld hardware, removes the upstream automatic welcome tour, and uses native
physical-keyboard presence for automatic OSK behavior. Accessibility remains an
explicit override; missing event actors propagate safely. These are shared Shell
changes, with physical qualification tracked separately from source/package checks.

`0297-keycap-key-path.patch`: the Keycap key path from the Fold investigation
(no per-key restyle or relayout of the keyboard, no hover on `keyboardBox`, one
pointer tracker over whole cells with touch correction, press-order rollover,
frame-time long press and repeat from event timestamps, repeat bound to a live
touch, grab-free alternatives, commits at once, sentence case from the
keyboard's own text, adjustResize through Mutter 0025, D-Bus activated haptics,
no per-key IBus traffic with layout sources). Rules and tests:
`docs/mobile/keycap-keyboard.md` ("Key path"). Shell .132.

`0298-keycap-press-path-and-lock-screen.patch`: a press costs a translation
(cached cell geometry, one stage read, no restyle: a tint actor and
per-character preview labels, priors computed in idle, haptic after the press
frame, tail-only surrounding text), and on the lock screen the keyboard serves
only the visible unlock entry, closes on lock and keeps the compact prompt
above it. Tests: `keycap-keypath-native.js`, `keycap-lock-native.js`.
Shell .133.

`0299-single-layer-shadows.patch`: every multi-layer shadow (lock/login
poster card, avatar, password field and focus ring, away well, Quick Options
radio hover, dock icons, detached dock folder) reduced to the single layer St
paints, ending the "Ignoring excess values in shadow definition" journal
flood; `tools/check-shell-shadows.py` guards it in the build.

`0300-keycap-cached-grid-and-press-overlay.patch`: key layers cached as one
texture, the pressed cap drawn over them, previews without offscreen text
caches shown by opacity above their keys, a warm-up that runs on a timer
after the keyboard shows, and a vocabulary built in 3 ms slices. Shell .137.

`0301-keycap-layer-switch-swaps-cached-layers.patch`: every key layer stays
shown and laid out at opacity 0 and the current one is opaque, so a layer
switch (sentence case, shift, symbols) reuses both cached textures; the grid
ratio, which re-pages the emoji panel and relays out the keyboard, is set only
when it changes; shift keys are restyled only when their latch changes; the
warm-up draws every layer into its cache. Shell .137.

`0302-keycap-warm-layers-after-every-show.patch`: Clutter queues a redraw of
every actor it maps, so each keyboard show invalidated every layer's cache and
the first layer switch after it (the first capital's release) drew a whole
layer. Layers are marked cold when the keyboard is mapped, its stage views
change or its layout is rebuilt, and drawn again one per frame while it
slides in or sits idle, never in a frame that handles a touch. Shell .137.

`0303-mobile-data-quick-toggle.patch`: a Mobile Data Quick Settings toggle
bound to `org.projectluma.MobileMode1` for modems that carry either IMS or
mobile data at a time; hidden where that service does not run. Quick Options
gives it a fifth utility slot. Shell .140.

`0316-st-reuse-prerendered-backgrounds.patch`: St drew, blurred and uploaded
a cairo-prerendered background (gradients, mixed borders) and its box-shadow
again whenever a paint state changed, so a focus moving between two styles
and every row of a list of identical rows paid for a CPU draw, a CPU blur and
a texture upload. Interned theme nodes now keep recently rendered prerendered
paint states (node, size, resource scale) in a 48 MB LRU that later paint
states copy from; entries go with their node and when its image files change.
On a Raspberry Pi 5 at 4K these draws were most of the TV quick panel's shell
CPU time. Shell .155.


`0317-blur-bound-pass-after-backdrop-copy.patch`: a background blur copies the
framebuffer under its actor, which ends a tiling GPU's pass over the frame;
the pass after it covered the whole framebuffer however little was drawn
(Raspberry Pi 5, 3840x2160: about 15 ms per blurred dock island, five per
frame). The blurred backdrop and the actor are drawn inside a clip of the
actor's paint box, so the driver can bound that pass (mutter 0027 bounds the
rest). Surfaces thinner than 256 pixels are downscaled for the blur like larger
ones (the copy keeps 16 pixels per side), a quarter of the pass work for the
dock; screenshots match the previous blur (SSIM 0.9996 or more). Shell .156.

`0318-st-selector-index.patch`: each new theme node was tested against every
selector of every stylesheet, about half of the Shell's CPU time while the
overview or Quick Options opened on a Raspberry Pi 5. Selectors are indexed per
stylesheet under their last compound selector's ID, first class or element
type, and a node is tested only against the selectors filed under its ID,
classes and type ancestry plus the few with none of those, in stylesheet order,
so the matched declarations are unchanged (checked on 30000 nodes across the
presentations). `LUMA_ST_NO_SELECTOR_INDEX=1` restores the full scan. Shell
.156.
`0319-blur-keep-pass-textures.patch`: a background blur repaints every frame,
and each paint built a ClutterBlurNode with three new textures and two
pipelines, then copied its result into a further texture before drawing it to
the stage. The effect now runs the two gaussian passes itself (ClutterBlur's
shader; ClutterBlur is private to mutter) into textures kept while the actor's
size and downscale stay the same: the vertical pass samples the source copy
directly, the horizontal pass reads it, and the brightness pipeline draws the
result. Two fewer GPU passes and no texture allocations per blurred surface
and frame; on a Raspberry Pi 5 with the dock's four blurs and full redraws,
29% fewer GPU jobs and 22% less Shell CPU time, screenshots unchanged (SSIM
0.99997). Shell .157.

`0320-blur-hold-backgrounds-under-modal.patch`: a background blur's copy ends a
tiling GPU's pass, so the dock's blurred surfaces, drawn before a modal
dialog's full-screen lightbox, made every frame of the search overview opening
two full-screen passes (about 20 ms each at 3840x2160 on a Raspberry Pi 5;
frames took two refreshes). `Shell.BlurEffect.hold_backgrounds(owner)` keeps the
last blurred background of every background blur outside `owner` while its
actor stays where it was copied from; `release_backgrounds(owner)` (or
disposing `owner`) ends it. ModalDialog holds while it has a lightbox and is
not closed. Headless at 3840x2160 with full redraws: 45% fewer GPU jobs across
overview open and close; the open overview's screenshot is unchanged (SSIM
0.99999). Shell .157.

`0321-luma-setup-welcome-cover.patch`: the first session after Luma's
first-boot setup (`/var/lib/luma-setup/welcome/<user>`, until
`~/.local/state/luma-setup/welcome-done`) opens on the setup's last frame.
`luma-setup-cover.service` starts with the Shell and draws that frame again
from the same data, code, wallpaper, softening and text settings. At the top
of the startup animation the Shell waits (15 s at most) for that window's
title to say its first frame is drawn, then shows the stage: a clone of the
window above everything, `uiGroup` at opacity 0. With Luma's gdm (patches/gdm)
the setup keeps the screen while this session starts paused; at
`startup-complete` the Shell writes `/run/luma-setup/session/cover-ready`,
the setup holds its frame and gdm switches here, and `registerDisplayWithGDM`
waits for the first frame on screen, since registering ends the setup's
session. The cover lifts (1.1 s fade) and the window closes. Without the
setup's frame, the cover is a blurred wallpaper of the Shell's own. The
cover window never animates in. Shell .158.

`0322-tv-home.patch`: registers the TV posture's sources in the JS resource
(`lumaPresentation/tv.js`, `tvModel.js`, the generated `tvTokens.js` and the
pre-blurred `tv-backdrop.jpg`) and lists `tv.js` for translation. The sources
live in `src/luma-shell-presentation/` and are copied in `%prep` like the rest
of the presentation. `presentation.js` hands the screen to `TvPresentation`
when the shell-state snapshot's `posture.effective` is `tv`; its handheld
machinery stays on Desktop underneath, and a snapshot without a posture (an
older shell-state) behaves exactly as before. In TV posture the TV home
(Home, Apps, Search) replaces the Dash, panel, overview and sticky stack;
applications run full screen, and minimising the last one returns to Apps. Flatpak's export keeps only allowlisted desktop keys, so for an entry with `X-Flatpak` and no TV keys the TV home reads `X-Luma-TV*` from the app's own deployed desktop file (system or user installation only, `tvModel.js` `flatpakTv`; cached until the installed apps change) and its tile from the deploy's `share/luma-tv/`. Test: `tv-flatpak-policy.js` in %check. Shell .160.

`0323-tv-keyboard.patch`: the TV posture of the Keycap keyboard. While
`TvPresentation` holds TV posture (`Main.keyboard.setTvPosture()`) every field
gets the keyboard (a remote is a keyboard without letters), opening when a
field takes the input focus and closing when it leaves; window moves, panel
toggles and the window-slide/adjustResize paths are skipped. Layout: the
language model laid out by `tvKeyboard.js` as an aligned 11-column grid
(Android TV's Leanback keyboard: digits and delete, three letter rows filled
with @ _ & , . - ?, then 123, shift, space and the action key; Left/Right
wrap, Up/Down keep their column), number pads kept; look from the
`tv.keyboard` tokens as inline styles in TV units, dark, no tool strip,
suggestions or previews. The remote's focus is a key-material actor in the
layers' parent (the cached layers are never redrawn); arrows, OK, Escape and
Escape are Mutter accelerators only while the keyboard is open (a remote's
Back arrives as Escape, see 0324), OK on an
Enter key acts on release, Back or Up from the top row closes and arms OK to
reopen. `InputMethod` reports printable keys from real devices
(`reportPhysicalKeys`, TV only), which close the keyboard. The keyboard
exports `org.projectluma.Shell.Keyboard1` (`SetActionLabel`, `Visible`,
`Height` in TV units); docs/developer-platform/tv-mode.md "Typing". Test:
`tv-keyboard-policy.js` in %check. Outside TV posture nothing changes.

`0324-tv-input.patch`: registers `lumaPresentation/tvInput.js` and its pure
rules `tvInputModel.js` in the JS resource. `TvPresentation` runs `TvInput`
only while it holds TV posture: gamepads read through libmanette
(`gi://Manette?version=0.2`, optional; Recommends libmanette) become TV keys
from a Clutter virtual keyboard (D-pad and left stick = arrows at the
`tv.input` repeat pace, South = Return, East and Select = Escape, Start =
the quick panel (0329), Guide or Select+Start = the TV home), and remote keys that are not TV
keys (XF86Back, XF86Close, XF86OK, XF86Select, XF86HomePage, XF86RootMenu,
XF86MenuKB, XF86ContextMenu; CEC keys through rc-cec) are Mutter accelerators
re-sent as TV keys. A pad reaches only the Shell, the TV keyboard and
`X-Luma-TV-Presentation=tv` apps, never a window whose process claimed the
pads (`org.projectluma.Shell.Remote1.ClaimGamepads`); other applications read
the pad untouched. The pad is never grabbed. docs/developer-platform/tv-mode.md
"Remotes and gamepads". Test: `tv-input-policy.js` in %check.

`0325-tv-dialogs.patch`: registers `lumaPresentation/tvDialogs.js` and its
pure rules `tvDialogsModel.js` in the JS resource. While `TvPresentation`
holds TV posture, `TvDialogs` adapts every `ModalDialog` as it opens (Wi-Fi,
VPN and keyring secrets, the administrator prompt, end session, mounts, run,
access): the card takes the `tv.sheet` scale, type and material with its live
blur off, entries become recessed fields with the TV keyboard's action key
named after the default button, buttons become TV actions with the focus as
the one key, and the card rises above the keyboard. The focus is kept inside
the dialog that holds the grab (the TV home no longer takes it from under a
grab), and Back acts in the capture phase on the Escape button or a lone
button even if the focus was lost. Dialogs without buttons (Luma Search) and
every dialog outside TV posture are unchanged; `polkitAgent.js`,
`dialog.js` and `modalDialog.js` are not patched. docs/developer-platform/
tv-mode.md "System dialogs". Test: `tv-dialogs-policy.js` in %check. The sheet width is whole pixels and a card its dialog placed itself is restyled once per width of its own, so restyle and placement converge at a unit that is not whole (1280x800). Shell .161.

`0326-tv-screen-edges.patch`: registers `lumaPresentation/tvScreenEdges.js`.
In TV posture `TvPresentation` scales `Main.uiGroup` (the TV home and every
window) about the centre by `1 - tv-screen-edges/100` (shell-state key,
0–10 %), live, for a TV that overscans; leaving TV posture restores scale 1.
Settings › Display › Fit › Screen edges writes the key. Without the key (an
older shell-state) nothing changes. Applies after 0325.

`0327-tv-quick-panel.patch`: registers `lumaPresentation/tvQuickPanel.js` and
its pure rules `tvQuickPanelModel.js` in the JS resource. In TV posture, OK on
the TV home bar's weather | time cluster (Right past Search) or a long press
of Home (`tv.quick_panel.home_hold_ms`; a remote's Home or CEC Root Menu, a
pad's Guide; Select+Start still goes home at once) opens the quick panel:
a full-height sheet sliding out from the right screen edge that adopts the bar's
cluster as its header. It is a view of the
existing Quick Options and notification list, not a second backend: the
account (AccountsService), NetworkManager's Wi-Fi toggle, gnome-bluetooth's
toggle and the Do Not Disturb setting as chips, the output stream slider and
its devices, MessageTray's notifications (OK runs the default action, Clear
all dismisses as the tray does), Settings, Sleep (suspend, or the
screensaver's blank where logind cannot suspend) and Power (Restart… and
Power Off… through SystemActions, confirmed by the TV dialog). Rows without
a backend are not drawn. Back or Left off the island closes it and the focus
returns to the cluster. docs/developer-platform/tv-mode.md "The quick panel".
Test: `tv-quick-panel-policy.js` in %check. Leave TV Mode (a row of its own right under the toggles, shown while TV was chosen in Quick Options) closes the panel and calls the shell state's `SetPosture('automatic')`, as Quick Options' mode picker does, so the saved presentation returns. Shell .160.

`0328-tv-app-switcher.patch`: registers `lumaPresentation/tvAppSwitcher.js`
and its pure rules `tvAppSwitcherModel.js` in the JS resource. In TV posture,
Home pressed twice (`tv.app_switcher.double_ms`) opens the app switcher: the
running apps (`Shell.AppSystem` and `sessionApplications.js`, newest first in
Alt+Tab order) as cards of their latest window picture (a `Clutter.Clone`) or
TV tile over the TV home's scrim, the bar staying. OK switches, Back returns.
Up, a held OK or Menu on a card offers Close, the desktop's Quit
(`requestQuit`); an app still running after `force_after_ms` offers Force
Close (`Meta.Window.kill()`, as the not-responding dialog). The TV home's
tiles get a running dot and a held-OK menu with Open and Close. A single Home
now goes home after the double-press window. docs/developer-platform/
tv-mode.md "Closing apps". Test: `tv-app-switcher-policy.js` in %check.

`0329-tv-pointer.patch`: registers `lumaPresentation/tvPointer.js` in the JS
resource. In TV posture the pointer hides the moment a remote, pad or keyboard
key arrives and after `POINTER_IDLE_MS` (3 s) of rest, through Mutter's
cursor tracker (`inhibit_cursor_visibility`); motion, a click or a scroll
shows it. The posture's end always shows it again. The same branch makes a
pad's Start the system pause menu (the quick panel over any app; a game that
claimed the pads keeps it), adds `Remote1.ShowQuickPanel` for an app's bar
clock, and taps a Shell-held accelerator (XF86Launch9, at most every 5 s) on
pad input so Mutter's idle time sees a pad. The event filter is not scoped to
the stage: while the cursor is hidden Mutter does not pick for the pointer, so
motion carries no actor and a stage-scoped filter never sees it. Test:
`tv-input-policy.js` (with `tvPointer.js`) in %check.

`launcherFolders.js` (0285): the desktop folder stack swaps a dock folder
tile's mark in, and the original back, below the tile's count badge, so the
badge paints above the folder art. Test: `dock-folder-badge-policy.js` in
%check. Shell .162.

`launcherFolders.js` (0285): the folder stack sizes the count badge with the
dock badge model's `badgeBox`, so a single digit is a circle and longer counts
a pill, the same as every other dock badge. Test: `dock-folder-badge-policy.js`
in %check. Shell .163.

`0330-luma-date-menu-calendar-only.patch`: the date menu (the clock in Quick
Options) is the calendar column alone: today, the calendar, and events with
world clocks and weather. It builds no notification list; notifications live
in the notification tray, Do Not Disturb in Quick Options, and media in the
shelf. `optionsSurface.css` drops the column's side margin. Test:
`date-menu-calendar-only-policy.js` in %check. Shell .164.

`0331-luma-date-menu-calendar-panel.patch`: the date menu's events list shows
what is coming up from now into next month, grouped by day, at most four rows
and then "N more this week"; a chosen day lists that day ("Nothing on
Thursday." when empty), and choosing it again goes back to today. Rows open
the event in Luma Calendar (`--event-uid` and `--event-day`, as its reminders
do); "N more" and Open Calendar open Calendar on that day (`--event-day`).
The month header (with Today when another month is on show) replaces the date
header; the month on show pages without choosing a day, arrow keys walk the
days, and each day's accessible name counts its events. Opening Calendar
closes the menu. The calendar server adds each
event's location and its calendar's colour to the extras dictionary.
`optionsSurface.css` styles the panel: today filled, the chosen day a ring,
hover a tint. Test: `date-menu-panel-policy.js` in %check. Shell .165.

`0332-handheld-greeter-keyboard.patch`: the on-screen keyboard fits a
handheld's greeter. The greeter builds no presentation, so the keyboard takes
Keycap's `standaloneInset` there (the thumb gap on a phone-width handheld
screen). Keys report no minimum height, so one label's fallback font (the
square root on the second symbols layer) no longer raises every row above the
Keycap rule and pushes the bottom row off a narrow screen. The login dialog
lays its content out in the height the keyboard leaves, as the unlock dialog
does. Test: `keycap-policy.js` (now also given `js/gdm/loginDialog.js`) in
%check. Shell .168.

`0333-cellular-status-indicator.patch`: the status area shows the modem's
state whenever the device has one. The network indicator draws a modem only
while mobile data is the primary connection, so a phone that was registered
without data, searching, or without a SIM showed nothing. `status/cellular.js`
reads ModemManager's modems over its object manager (never starting it) and
`lumaPresentation/cellularStatus.js` maps state, failed reason, SIM, 3GPP
registration and signal quality to one icon: GNOME's signal names while
registered (the handheld status bar redraws them as the Lucide signal glyphs),
`luma-cellular-no-service-symbolic` otherwise, `luma-cellular-no-sim-symbolic`
for a missing SIM. A searching modem still reports its last signal, so the
signal is drawn only once registered. While mobile data is the primary
connection the network indicator leaves the signal to this one. The two new
glyphs are Lucide's radio-off and card-sim (`vendor/lucide-shell-status`),
geometry unchanged, as symbolic strokes at the 1.6 status weight. Without a
modem nothing is drawn. Test: `tests/gnome-shell/presentation/cellular-status.js`
(source checks). Shell .169.

`0334-search-keeps-the-on-screen-keyboard.patch`: typing on the on-screen
keyboard no longer closes Search. Search closes on a press outside its painted
surfaces from a `captured-event` handler that runs before ModalDialog's, which
routes the keyboard's events while the dialog holds the grab; the first key
press counted as outside. Keyboard events are routed first. Test:
`search-keyboard-policy.js` in %check (runs the handler from the source against
stubs). Shell .170.

`0335-keycap-controls-in-the-thumb-gap.patch`: on a phone held upright the
thumb gap below the keys carries keyboard settings (left) and hide (right) in
one touch row (`Keycap.controlRow`, `min_row`) above the home gesture zone;
both leave the tool strip there. The gap was an empty keyboard-coloured band,
and hide lived only in the strip, which suggestions replace while a word is
typed. Other insets (tablet, landscape, Desktop, TV) are unchanged. Test:
`keycap-policy.js` in %check. Shell .170.

`0336-keycap-panel-corners.patch`: the keyboard keeps its outer keys above a
panel's rounded bottom corners. `bottomCornerClearance()` (safeAreas.js)
reads the display profile's corner exclusions on the bottom edge, in logical
pixels, and `bottomInset()` (keycap.js) keeps the keys above them in every
mode, Desktop included; where a phone's thumb gap is taller the gap and its
control row are unchanged. The greeter, which has no presentation, reads the
built-in panel's profile in keyboard.js and passes the clearance to
`Keycap.standaloneInset`. Test: `keycap-policy.js` in %check. Shell .172.

`0337-greeter-power-button.patch`: the login screen builds no presentation,
so the handheld power button (a short press blanks or wakes the display) did
nothing there. main.js builds a `HandheldPowerButton` of its own in greeter
mode, and the button (powerButton.js) skips the screen-shield lock when there
is no session to secure. Handheld device class only. The greeter's dconf (GDM
profile) also sets media-keys `power-static=@as []`
(config/mobile/luma-greeter-handheld.dconf), as luma-shell-handheld.dconf
does for the session, or gsd-media-keys takes the key first at boot.
Shell .175.

`0338-window-corners-flatpak-instance.patch`: corner ownership covers a
Flatpak's whole instance. Mutter reports the D-Bus peer as the PID of a client
it connected through its service channel, and Filer connects that way, so its
windows carried the instance's xdg-dbus-proxy, which never loads libadwaita:
Filer was masked like a Chromium window and, maximized, the mask cut its own
shadow out of the corner squares. A window whose process did not load
libadwaita is now left alone when another process in its `app-flatpak-*.scope`
did. Test: `window-corners-first-commit.js` in %check. Shell .176.

`0339-search-names-phone-and-tablet.patch`: Search names the device it runs
on. The mobile presentation says "Search this phone" and "Everything on this
phone, in one place.", the tablet presentation "tablet", and both hide the
"esc" chip, which means nothing without an Esc key; an outside tap still
closes Search. The desktop keeps "this machine" and the chip. Test:
`search-keyboard-policy.js` in %check. Shell .177.

`0340-keycap-phone-key-arrangement.patch`: the letter and symbol pages take
the phone arrangement of Gboard and AOSP LatinIME. Delete ends the last letter
row (after M), Enter ends the bottom row, and the bottom row is ?123, comma,
language (several input sources) or emoji, space and period. Shift, delete,
?123 and Enter are 1.5 keys wide; space is 4 on the letter pages and 3 on the
symbol pages, where `_` and `/` sit beside it; a nine-key middle row is inset
by half a key on each side. `Keycap.phoneLevels()` builds the rows from each
language's layout file. Number pads, terminal layouts and TV are unchanged.
Test: `keycap-policy.js` in %check. Shell .178.

`0341-keyboard-destroy-height-handler.patch`: a keyboard destroyed while shown
(a mouse or keyboard plugged in turns the on-screen keyboard off) disconnects
the keyboard box's height handler that showing it connected. The handler
outlived the actor and wrote translation-y to it on every later monitor change.
Test: `keycap-policy.js` in %check. Shell .179.

`0342-keyboard-tap-focused-field-opens.patch`: a text field focused by a tap
opens the on-screen keyboard on the first tap. Mutter shows the keyboard only
when a client enables a text input that is already focused, and GTK asks from
the click release, which comes before the focus for the first field in a
process (the text input is bound lazily) and for fields that take the focus on
release. The keyboard remembers the window under the last touch; a text input
focus-in on that window while the finger is down, or within 500 ms of it
lifting, opens it, unless the field arrives with its text selected (focused
by the application, as a page opening selects its first field). Touch events
come only from touchscreens, so pointer and keyboard use are unchanged.
Test: `keycap-policy.js` in %check. Shell .180.

`0343-keyboard-first-touch-arms-tap.patch`: the keyboard manager, not the
keyboard, records the window under the last touch for 0342. The manager
creates the keyboard only after it learns the last device is a touchscreen,
which is after that touch went down, so the first touch after startup or
after a mouse or touchpad was used went unrecorded, and a field focused from
the release (Notes' search) got no keyboard on that tap.
Test: `keycap-policy.js` in %check. Shell .181.

`0344-keyboard-dialog-keeps-keyboard.patch`: on Mobile and Tablet the
keyboard shrinks the work area as it opens and Mutter places again the
windows that are not full screen, so a dialog centred on its parent moves
up. The keyboard took that move for the person moving the window and closed
in the frame it opened, on every tap in a dialog's fields (Settings' Access
Point Names editor). Where the keyboard resizes windows only a grab closes
it; Desktop is unchanged.
Test: `keycap-policy.js` in %check. Shell .182.

`0345-screenshot-pick-colors-once.patch`: handheld status and gesture ink
samples its six application-edge points from one full-stage paint instead of
six. The bounded native `pick_colors()` call preserves the existing backdrop
blur capture and releases the image immediately. Test:
`tests/gnome-shell/presentation/status-ink-capture.js`. Shell .183.

`0346-keyboard-tap-on-field-shows.patch`: on a phone's greeter and lock
screen a tap on the password field rarely opened the keyboard. A Shell
entry's text asks to toggle the keyboard on every tap, so a tap on the
focused field closed an open keyboard and the prompt moved back down from
under the finger. On Mobile and Tablet, and on a handheld or tablet greeter,
a tap on a field only shows the keyboard (as on Android and iOS); its hide
key closes it, and Desktop and TV are unchanged. Only the entry's text line
took a tap: a tap on the rest of the auth prompt entry's box, about half of
what a finger sees, did nothing, and now focuses the field and opens the
keyboard. Test: `keycap-policy.js` in %check (now also given
`js/gdm/authPrompt.js`). Shell .184.

`0347-gdm-hidden-user-list-focus.patch`: the screen shield activates the
greeter's login dialog on every idle blank, and activate() focused the user
list, which the poster (0227) keeps hidden. Its items are never mapped, so
the list retried moving the focus before every redraw and asked for that
redraw each time: the blanked greeter drew a frame every refresh (about 180
wakeups a second and 9 % of a core on a Pixel 8 Pro, memory bus at its top
clock) and typed keys went to the hidden list. activate() now focuses the
list only when it is shown. Test: `keycap-policy.js` in %check. Shell .185.

`0348-file-drag-out-of-shell.patch`: files shown by the Shell can be dragged
into applications, as if from Filer. `lumaFileDrag.js` is the primitive any
surface uses: `attach(actor, {files, kinds, preview, began, ended})` makes an
actor a drag source, and the drag is Mutter's `MetaDataDrag` (mutter 0031),
so Wayland, Xwayland and Flatpak clients all see an ordinary drag. It offers
Filer's types in Filer's order: paths as text, the URI list and a document
portal FileTransfer key (`shell_util_open_paths()` gives the O_PATH
descriptors; writable, falling back to read-only; stopped 30 s after the
drag). Shift moves, Control copies, a plain drop copies. Over the Shell it
uses the targets a drag from Filer uses (`xdndHandler`): an application's
dock tile opens the files, and a dock folder tile now takes files and
folders in through Filer's `org.gnome.Nautilus.FileOperations2` (GIO
copy or move without replacing as the fallback); dropped back into its own
folder, nothing happens. A pointer press becomes a drag past 8 px, so a click
stays a click; on touch a long press (450 ms) lifts the item and the first
movement drags it, and moving first scrolls the list. The drag image is the
files' faces, stacked with a count, and is hidden from pick. Dock folders
(0180, 0285): Stack rows, Grid cells and the desktop panel's cards are drag
sources; Control-click toggles and Shift-click extends a selection, and a
drag of a selected item carries the selection. During the drag the surface
is transparent and hidden from pick; a drop closes an attached surface,
anything else brings it back. Without mutter 0031 nothing changes. Test:
`file-drag-policy.js` in %check. Shell .186.

`0349-well-background-apps.patch`: the Well showed only kept apps and put
every other status item behind a generic grid button, even a single one. It
now shows status items while they fit (four on a desktop or tablet, three on
a fold, two on a phone, by `formOf`) and folds the rest only when two or more
would be hidden; kept, attention and recording items always stay in view. The
overflow shows the stacked faces of the apps it holds and their count. A
Chromium-family browser (Chrome, Chromium, Edge, Brave, Vivaldi, Viola) names
every status icon `chrome_status_icon_<n>`, so a web app's icon was labelled
with the browser's name. A status item now resolves to one installed app: the
desktop entry it names; for a browser's item, the web app its tooltip names
(`<browser>-<id>-<profile>.desktop`, `StartupWMClass=crx_<id>`), else the
browser; the browser is told apart by the item's owner process (D-Bus
connection PID: window tracker app, else `/proc/<pid>/exe`), and the tooltip
is read over D-Bus because the AppIndicator host does not keep it. Its name,
face and pin key come from that app. A browser
notification whose origin line is an installed web app's site goes to that
web app. Rules: `js/ui/lumaWellModel.js` (no gi imports). Test:
`well-overflow-policy.js` in %check. Shell .187. A right click on an embedded
(XEmbed) icon, which is what Wine makes, goes to the app, which opens its own
menu; the Well has none to show for it.

`0350-app-mixer.patch`: the Sound output page lists System sounds and every
app with a sound stream under the outputs, from
`org.projectluma.AudioDevices1` version 2. Each app is the shared filled
level (`FillSlider`, which gains a `meter` drawn along its foot) with the
app's icon and name, then a mute key and an output key that opens the
outputs under the row. Meters are watched only while the page is on screen.
The model (`AppMixer`, the output slider's `appMixer`) also feeds the TV
quick panel, which lists each app's volume under the outputs. On a compact
(phone) drawer the detail page is no longer capped at 420 px.
The service's level probes (`org.projectluma.AudioDevices`) are skipped by
the microphone indicator, strip and status well, as pavucontrol is. Without
the service or before version 2 the page is unchanged. Test:
`app-mixer-policy.js` in %check. Shell .188.

`0360-sound-page.patch`: Quick Options' sound sheet is the Sound page. The
master volume is the main page's filled level; the outputs are a two-column
grid of chips named and drawn by `org.projectluma.AudioDevices1` version 3
(`label`, `kind`; more than four show the three used last and "More…", which
opens the device list of 0119 with the AirPlay picker); "Playing" is one
LumaUI media row per app with a stream (`mediaRow.js`, the St row drawn from
the LumaMediaRow tokens in `mediaRowTokens.js`): artwork badged with the
app, the player's title, where it plays or that it is paused, its volume
and a play key, three rows before the list scrolls in its well; "Volume
mixer" opens Settings. The page (`soundPage.js`, rules in
`soundPageModel.js`) holds the mixer model only while its sheet is mapped,
watches no levels and runs no timers. Arrows move between rows, Left and
Right step a row's volume by 5 %, Space plays or pauses, M mutes, Esc
returns to the main page. A phone's or tablet's drawer uses the touch row
(56 px, a 44 px key); the TV quick panel lists the same rows and OK plays or
pauses. 0350's `AppMixerRow` and `AppMixerSection` are removed. Without the
service or before version 3 the sheet is the output list. Tests:
`sound-page-policy.js`, `app-mixer-policy.js` in %check. Shell .192.

`0356-blur-one-target-per-framebuffer.patch`: `ShellBlurEffect` keeps its
textures, pipelines and cache state per framebuffer (each stage view, and
off-stage captures), at most four, dropping one unpainted for 5 s. A
background blur copies and blurs only the part of the actor inside that
framebuffer and draws it over that part; the corner mask takes the covered
rectangle. One set of textures for every view reallocated them on each
paint of an actor seen on views of different scale or size: a full-screen
scrim over monitors at 1, 1 and 1.25 turned over about 9 GB of GPU memory a
second. The stale-background test compares the redraw clip with the part of
the actor on that view, so an actor across monitors no longer asks for a
frame on every view every frame. `shell_blur_effect_get_framebuffer_allocations()`
is for tests. Test: `tests/gnome-shell/screen-sharing` `MODE=perf`. Shell .190.

`0357-share-previews-snapshot.patch`: Share previews draw into their own
framebuffer at the tile's size and take the source again at most once a
second (`SnapshotEffect`), and the picker holds the backgrounds outside its
card while it is open, so the scrim keeps the blur it opened with. Live
clones redrew every tile, and re-blurred the scrim over the whole desktop,
on every frame a window under it changed. Shell .190.

`0351-screen-share-waits-for-unlock.patch`: Luma Share's picker is never
shown over, under or during the lock screen. `Choose` while the session is
locked, or while the screen shield is up or going away, is held unanswered
and shown after unlock, where the person can still deny it; a picker on
screen when the session locks releases its grab and hides, unanswered, and
comes back after unlock; `Cancel` answers a held request. The lock screen
shows its pointer on any pointer motion (`position-invalidated`), so a dialog
over the lock screen that takes the grab no longer leaves the pointer
hidden. With Mutter 0035 (shares pause instead of ending at the lock) and
luma-portal 1.luma.13 (requests wait for unlock, one picker at a time).
Test: `tests/gnome-shell/lock-screen-sharing/run.sh OUT lock`. Shell .191.

`0352-screen-share-ring-follows-the-window.patch`: the shared window's ring
follows the window's outline: `windowCornerRadius()` (lumaWindowCorners: 15
for application windows, maximized and tiled included; 0 for fullscreen,
Android and Mutter-framed X11 windows), a 2.5 violet line from the window's
edge out and a halo that falls to zero 11 beyond it, inside the actor. Drawn
as a function of the distance from the window, so it is concentric at every
offset. Eight pieces (corners and edges) whose images depend only on radius
and display resolution; moves and resizes draw nothing. Test:
`tests/gnome-shell/lock-screen-sharing/run.sh OUT ring` and `measure.py`.
Shell .191.

`0353-screen-share-tiles-show-their-screen.patch`: a Screens tile shows its
own monitor: the background, the windows on that monitor and the Shell's
chrome there, each cloned where it is less the monitor's origin, clipped and
scaled at the monitor's aspect (the old single clone of `window_group` was
allocated at the stage origin, so every tile showed the whole stage). The
tile takes the display whose layout index is its monitor's (the display list
is sorted for naming, so tiles had other monitors' names, connectors and
sizes) and shows the display's current mode. Test:
`tests/gnome-shell/lock-screen-sharing` MODE=screens. Shell .191.

`0354-screen-share-pill-out-of-streams-and-dismiss.patch`: `CaptureHidden`
skips paints carrying `CLUTTER_PAINT_FLAG_CAPTURE` (Mutter 0036 marks every
`clutter_stage_paint_to_framebuffer`) instead of guessing from the
framebuffer, which hid the pill on screen whenever an ancestor was redirected
(flicker); while mapped it inhibits capture copies so monitor streams paint
the stage rather than copy the screen (the pill was in shared screens). The
pill gains Dismiss: the pill goes away for the running shares, the status
cluster's sharing mark stays and brings it back. Shell .191.
`paintsOnScreen()` reads the flag only where the Clutter typelib has
`ClutterPaintContext.get_paint_flags()` (Mutter 0059); without it, a call on
every paint threw a TypeError, and it keeps the framebuffer test.

`0355-screen-share-ends-with-the-share.patch`: a share's ring and pill end
when its Mutter screen cast session closes (`mutter-session` from
luma-portal 1.luma.13) or when the portal backend's bus name vanishes or
changes owner, not only on `SessionClosed`. Test:
`tests/gnome-shell/lock-screen-sharing` MODE=lifecycle (application killed,
backend killed, backend stopped, Mutter session stopped). Shell .191.

`0358-notification-pill-breathes-once-per-notification.patch`: the pill's
glow breathed six times (7.8 s at the refresh rate on the primary monitor)
every time `_breathe()` ran: on each `_render()`, on mapping the glow and on
session mode changes. With an unread notification, closing Quick Settings, a
menu or the overview mapped it again and started over (headless, three
monitors: 130 dispatches/s and 280 main-thread wakeups/s for eight seconds
after each, 0 after the fix). The breaths now belong to the notification
that arrived (`receive()`); a breath in flight is not restarted and an
interrupted series finishes the breaths left. Tests:
`tests/gnome-shell/notification-breaths-policy.js` (in `%check`),
`tests/gnome-shell/idle-cost`. Shell .193.

`0393-layer-shell-surfaces.patch`: layer-shell surfaces (Mutter 0043-0045) in the Shell, `js/ui/lumaLayerShell.js` and its pure model `js/ui/lumaLayerShellModel.js`. The compositor's layer overlay group goes right above `global.window_group` in `uiGroup`: overlay surfaces cover every window, full-screen ones included, and stay under everything the Shell draws (panel and shelf, notifications, Quick Options, on-screen displays, the screen-share picker, portal and polkit dialogs, the end-session dialog, the lock screen); it is hidden with the windows in the overview. While the screen shield is up `set_layer_surfaces_hidden(true)`: no layer surface is shown, gets input or holds the keyboard. Grants are read from the permission store (table `luma`, entry `display-over-apps`; row tokens `overlay` granted, `-overlay` refused, `used-overlay@T` last used, `asked-overlay@T` offered, likewise `background`, `panel`, `keyboard`) before any app connects, pushed with `set_layer_shell_grants()` and followed through the store's `Changed` signal. A surface Mutter fades gets a name tag the Shell draws (design-center 858103d, `mockups/overlay-perms/faded.html`): a 26 px pill 6 px above the surface's top-left corner, or inside it inset 6 px with no room above, with the app's 16 px icon and name (Figtree 12/650), on rgba(18, 19, 22, 0.86) with a 12 px background blur and a 1.5 px ring in the LumaUI `overlay` colour (`config/shared/design-tokens.json`, written into `lumaLayerShellTokens.js` in `%prep`), stacked right above the overlays. `org.projectluma.LayerShell1` at `/org/projectluma/LayerShell` on the Shell's bus name: properties `Surfaces` `a(ssuubbt)`, `OverlayApps` `as`, `FadedApps` `as`, `Apps` `a{sa{sv}}` (granted, refused, used, last_used, asked); methods `SetCapability(s app, u capability, b allowed)` and `Stop(s app)` (unmaps the app's overlays for the session, grants unchanged); signals `Clamped(s app, u capability, b offer)` and `Used(s app, u capability)`. The status indicator and the offer here are unstyled placeholders on that interface (Allow, Not now, dismissing counts as Not now, offered once per app and capability); their design is built on top. Test: `tests/gnome-shell/layer-shell-policy.js` (in `%check`). Shell .203.

`0394-layer-permissions-indicator-and-offer.patch`: the design of 0393's status indicator and offer (design-center 858103d, `mockups/overlay-perms/`), `js/ui/lumaLayerShellIndicator.js` and its pure model `js/ui/lumaLayerShellIndicatorModel.js`. The status cell is the first column of the shelf's status slots (`panel.js` `setOverlayCell`), spanning both rows: one or two overlaying apps' 16 px icons ringed in the LumaUI `overlay` violet (1.5 px, and a 3 px dark separation ring), or the most recent icon and a violet "+N"; it shows while an overlay surface is mapped and leaves 2 s after the last one goes, and shows an app holding the keyboard through a layer surface with a keyboard badge. Hover: the shelf tooltip ("Diskord is displaying over other apps", "3 apps are displaying over other apps", "Diskord has the keyboard"). A click opens a 312 px shell pop (placed by `lumaShelfSurface.js`): "Over other apps", a well list with each app's 32 px icon, name, a violet dot and "what · how long" (the surface namespace as Voice overlay, Call bubble, Game stats or Overlay), Stop (`Stop`: unmapped for the session, the grant kept) and Overlay settings (`launch-panel` `applications` `overlay-apps`); a click never stops anything. Phone: the cell first in the status bar's right group, the list a bottom drawer (28 px top radius, 60 px rows, 40 px Stop). TV: the cell in the top bar's status group, the list a quick-panel page at TV scale with the focus on the first Stop. The offer is the shell's standard notification banner from the app's own source, with the Settings icon as a badge only the Shell sets (`messageList.js` `lumaShellBadge`), the capability's name as the title (as Settings names it) and the question as the body, and Allow and Not now as ordinary actions with neither a default; dismissing it counts as Not now. On TV, where the lip is hidden, it is a toast at the top right at TV scale with the focus on Not now. The name tag on a faded overlay draws its ring outside the 26 px pill. Every app icon here (the cell, the rows, the name tag, the TV toast's tile and badge, the offer's Settings badge) is drawn through 0389's `syncAppIconPlate`, its plate filling a masked clip; numbered after 0393 so it builds on 0389 and 0393. Tests: `tests/gnome-shell/layer-shell-indicator-policy.js` (in `%check`); conform scenarios `overlay-indicator`, `overlay-indicator-tv`, `overlay-offer`, `overlay-offer-tv`, `overlay-faded` (pixel mode). Shell .204.

`0382-share-picker-marks-windows-hidden-from-capture.patch`: a window that
keeps itself out of screen captures (`Meta.Window:hidden-from-capture`,
Mutter 0042, ADR-053) is marked on its window tile with an eye-off chip,
"Hidden from screen sharing", which follows the property live and joins the
tile's accessible name; sharing that window still shows it. Screen tiles
leave such windows out of their clones, so a screen preview shows what the
screen share will. Tests: `tests/mutter/window-capture`. Shell .197.

`0383-app-permissions-folder-offer-and-review.patch` (ADR-052 step 3): a
`Refused(app, folder)` from `org.projectluma.AppPermissions1` becomes the
standard notification banner from the app's source, the Settings icon as the
Shell's badge (`lumaShellBadge`), "Music folder" / "Let Tide use your Music
folder?", Allow and Not now (`AnswerOffer`; dismiss is Not now). On a TV the
same banner at x1.5, top right, focus on Not now. `ReviewRequested` becomes
Valet's "Kiln installed" notification whose Review runs `luma-install
--review`. `lumaPermissionOffer.showOffer()` is the offer surface the layer
permission offer (0381) can share. Tests: `tests/gnome-shell/app-permissions-policy.js`.
Shell .208.

`0404-connect-sync-approval-card-status-and-restoring-tiles.patch` (ADR-054,
design-center 38858a5 `mockups/connect-sync`) reads
`org.projectluma.ConnectSync1`. Another device asking to join raises a
Shell-owned card at the top centre on every member ("Approve ThinkPad?", the
six digits, Not me and Approve at equal width; ApproveJoin / DenyJoin) that
stays until the request is answered anywhere. A status cell joins the
island's slots (`QuickSettings.setStatusCell`) only while syncing, paused or
needing attention; its pop gives the state, one sentence, one action and
Sync settings. Storage full and Removed from Sync post one banner each. An
app still restoring has a dimmed tile with an accent ring and opens its row in
Valet (`luma-installer --restore APP`). Phone: status bar cell, drawers; TV:
x1.5, focus on Not me; its notices are the shared TV toast (tv.js) with their
actions in the quick panel's list. A TV notice that informs is the toast;
one that asks for a decision is an offer card (0383). Re-review B3/S1/B2 (design-center f10cf9b): the card comes as soon as a
join is answered, before its code exists ("Waiting for its code", Approve
off until it arrives); held requests get no card; a `new_recovery_key`
attention shows New recovery key with Show new key… (`('users', ['sync',
'newkey'])`). `%check`: `tests/gnome-shell/connect-sync-policy.js`;
in a session: `tests/gnome-shell/connect-sync-session-probe.py`.

`0385-notification-lip-ink-on-the-phone.patch`: the phone presentation
paints the notification lip in the Dock's dark palette in every appearance
mode (`src/luma-shell-presentation/presentation.css`) and turns the lip's
material off, but the binding kept the appearance mode's classes on it: in
Light the lip carried `luma-surface-light` and its text, source line, time
and buttons took dark ink on the dark surface.
`SurfaceMaterialBinding.setClassTreatment()` lets a host that paints a
surface's fill itself name the treatment of that fill (null follows the
mode again); the lip names `dark` while the presentation is `mobile`.
Desktop and TV are unchanged. Shell .198.

`0386-notification-lip-card-measured-at-its-width.patch`: the lip
measured its card at the lip's width, but the card sits inside the
surface's border (a 1 px rim at each side on the phone), 2 px narrower. A
body that fit one line at the measured width wrapped in the card, the lip
kept the one-line height, and its clipped surface cut off the actions. The
card is measured at the surface's content box. Shell .199.

`0387-icon-mask-cuts-in-actor-pixels.patch`: LumaIconMask measured its
corner in the offscreen texture's coordinates, and that texture is the
actor's enlarged paint volume (37 px for a 34 px notification tile), so
the corner was cut 1.5 px outside the icon around a larger circle and
the art's own corner showed instead. The mask maps texture coordinates
back to the actor's pixels, the mapping LumaRoundedClip already used
(now shared), with the radius a fraction of the actor's shorter side.
Notification tiles, dock icons and the shelf's media and status icons
take the corner they ask for. Shell .200.

`0388-notification-lip-card-keeps-the-rim-pixel.patch`: the lip was as
tall as its card, and the surface's 1 px bottom rim sat inside that
height, so the card was laid out a pixel short and the clip took the
pixel from its actions (a 120 px card in 119, 30 px buttons in 29). The
card and tray take the surface's own measure, rim included; the pill
keeps its height. Shell .200.

`0389-app-icon-plate-fills-the-tile.patch`: the LumaUI app-icon plate.
A v4 app icon draws its plate as a rounded square, 860 on its 1024
canvas; at a tile's size that plate was 84% of the tile. `js/ui/lumaAppIconPlate.js`
reads an icon's SVG once per path and modification time: when its first
drawn element is a rounded square centred on a square canvas, the icon's
texture is rendered at least that large and the icon is scaled about its
centre so the square meets the tile's edges exactly; the tile's clip takes
the margin. A raster, legacy,
third-party or unreadable icon is drawn at the tile's size on a plate the
Shell draws behind it (`.luma-app-icon-plate`), never cropped. Used through
`iconMask.js` `syncAppIconPlate` by the notification tile (its art now one
clipped, masked actor) and the app badge (a ring around a 16 px clip).
Test: `tests/gnome-shell/app-icon-plate.js` (in `%check`). Shell .201.

`0392-session-snapshots-and-restore.patch`: the session survives log-out, restarts and crashes (ADR-055). `lumaSession.js` snapshots every application window in stacking order (app, key, monitor with vendor/product/serial, workspace, frame and floating rectangles absolute and as a share of the work area, state, minimized, above, focus, LumaUI app state) on lock, suspend (sleep delay inhibitor, 2 s), lid close, log-out (the end-session dialog, after which nothing more is written), shutdown (logind `PrepareForShutdown`) and at most once a minute while windows change, into `$XDG_STATE_HOME/luma/session/current.json` (0600). At login the last snapshot is restored once (`org.projectluma.session` `reopen-windows`, `excluded-apps`): apps start, each window is placed in its first configure (Mutter 0048) by its LumaUI key, toplevel tag, title or order, apps that don't reopen their own windows get `open_new_window` until their count is reached, and once every window has drawn the stack is ordered bottom-up, the workspace switched and the saved window focused. Another monitor layout maps windows by monitor identity, then built-in, then position relative to the primary, keeping each window's share of the work area. `org.projectluma.Session1` (`org.projectluma.Session`): `TakeRestore`, `SetWindowKey`, `SaveState`/`SaveRequested` for apps (a caller's Flatpak or app scope must match the app it names), `Snapshot`, `GetSnapshot`, `Restore` for unsandboxed callers (Connect Sync's Continue). Tested by `tests/gnome-shell/session-restore/run.sh` (three headless Shell runs over one home: save, restore at login, remap to another monitor). Shell .202.

`0395-continue-banner.patch`: Continue's banner (ADR-055; design-center `mockups/continue`). `lumaContinue.js` `ContinueBanner` is one standard notification that changes in place: the offer (app strip of 24 px icons, +N chip, Continue / Not now at equal width, the new-desktop line when windows are open here), restoring (apps not open yet at 32 %, a 4 px progress bar over the 20 s budget, Stop), the result (one summary line; Show grows the list in place: installing with a 3 px bar, not available, didn't open in time with Open, opened without a document, windows moved off a missing display; Done), the local result from Desktop (Open <app>, Show), and "Your windows continued on …". `messageList.js`: `notification.lumaContent` draws content under the body, built per message and rebuilt in place, and can ask for equal-width actions. `lumaSession.js` asks Connect Sync for an offer after unlock, resume and login (`GetContinueOffer`), takes it on Continue (`TakeContinue`), declines on Not now, records `continuedFrom`, and drives the banner from the restore (placed windows, Stop). Styles in `luma-continue.css`; Lucide `layers` as `luma-continue-layers-symbolic`. Captured by `tests/gnome-shell/continue-banner/run.sh`. Shell .205.

`0396-banner-lead-icon-draws-the-file.patch`: a banner's lead icon is the app icon's file drawn 1:1 in its 34 px slot (whole canvas: plate, margin and ambient shadow), as the banner designs draw it. `Message.setDrawsIconCanvas(true)` on every lip card skips the 0389 plate scale and tile mask for an icon with a plate. Shell .205.

`0397-banner-cards-cast-their-drop-shadow.patch`: a banner card (the notification lip's surface grown into a card) casts the banner designs' drop shadow, `0 18px 40px -18px rgba(0,0,0,.35)`. The surface clips its own painting, shadow included, so the shadow is a sibling widget (`luma-lip-drop-shadow`) behind it with the same box and corners; the island and pill states have none. Shell .205.

`0398-dock-icon-tiles-as-shelf-2.patch`: the dock's icon tiles as the
approved shelf-2: a 40 px tile (`DASH_TILE_SIZE`) with an 8 px gap
(`DASH_TILE_GAP`), an app icon drawn through `syncAppIconPlate` with its
icon bin as the masked clip, so its plate is the tile, cut as shelf-2's
squircle (30%, CSS corner-shape: squircle) and lit as its
`data-icon="lit"` (top sheen, bottom shade, 1 px white top rim, 0.5 px
white ring, 1 px dark bottom rim, each following the corner). An icon
without a plate sits on the dock's own gradient plate; the show-apps
glyph keeps its mask. `LumaIconMask` gains `squircle` and `lit` uniforms,
set on every paint from the effect's `squircle`/`lit` fields (off unless the
dock sets them; the GL program is shared, so an unset uniform would leak). For the dock's tiles only (`syncAppIconPlate(..., dock)`)
the plate helper follows group transforms (Prairie r42 draws the r40 art
1.12 times about the centre: plate 963.2 of 1024), and a plated icon keeps
the tile's size in layout so a clip that sizes to its child stays the tile;
banners, offers and the overlay indicator draw icons as before. Tests: `icon-mask-policy.js`, `app-icon-plate.js`
(in `%check`); conform `shelf-dock` (pixel mode, against shelf-2). Shell .206.

`0399-st-clamp-negative-margins-and-padding.patch`: StThemeNode stores margins and padding unsigned, so a negative value (`margin-left: -2px`) read back as 4294967294 px and the actor asked for a ~4.3e9 px width; its parent then laid out at 0 px (Connect Sync's phone page, #543). Clutter margins can't be negative, so St clamps a negative margin or padding to 0. `src/st/test-theme.c` covers both. Shell .207.

`0400-continue-phone-tv-and-pending-cards.patch`: Continue's phone, tablet and
TV forms (ADR-055 Phase C). Phone/tablet: the offer is the lip card and
becomes "Opening …" in place (the badge drops; the card isn't replaced), the
result list is a bottom drawer, and the source device's other apps wait in
the app switcher as pending cards until chosen. TV: no prompt; the home's
hero carries the item (app and device chips, minutes left, Continue and Start
over) over its artwork, which lumaSession sends as a JPEG of at most 96 KB
from the player's local cover art. Apps not installed here take their name
and icon from Depot's catalogue and media cache (host Depot or the Depot
Flatpak). Tablet: the phone's lip card (340) and drawer (400, centred, 16
above the foot, round corners); this sets every tablet lip card to the
phone's width. Captures: tests/gnome-shell/continue-banner
(POSTURE=phone|tablet|tv, TABLET=portrait, ART=file.jpg); the Depot lookup:
DRIVER=depot. Shell .209.

`0401-session-callers-held-by-pidfd.patch`: lumaSession's D-Bus callers
(TakeRestore, Snapshot, GetSnapshot, Restore) are identified through
GetConnectionCredentials' ProcessFD: another user is refused, and the pidfd
must still refer to the caller's pid (not a zombie) before and after its
namespace, Flatpak info and app scope are read, so a pid reused mid-check is
refused instead of read as the caller (as luma-shell-state does). A caller
whose details can't be read (a non-dumpable process) is refused by every
method; a broker naming a ProcessFD it didn't send is refused; .flatpak-info
must be a regular file. Refusals are ACCESS_DENIED and logged once.
`tests/gnome-shell/session-restore/caller-pidfd.sh` covers a live caller,
one that exits (or is left unreaped) mid-check, a pid taken mid-check
(ns_last_pid; SKIP where /proc/sys is read-only), each unreadable detail, a
broker without ProcessFD, and no fd left open. The number is assigned at merge.

`0402-passwordless-accounts-lock.patch`: every lock locks, also for an
account without a password. ScreenShield.lock() used to set the session
locked only when the account had a password, so for one without, the shield
went down at the first user activity, LockedHint stayed false, and `loginctl
lock-sessions`, `loginctl lock-session` and ScreenSaver.Lock (Super+L, via
gnome-settings-daemon) didn't lock. Now the unlock dialog of an account
without a password stays on the curtain on every form, and lifting it
(click, key, scroll or swipe) deactivates the shield with no authentication
prompt. `tests/gnome-shell/session-restore/passwordless-lock.sh` (as root in
the dev container: a user with a password and one without, under
fake-logind) checks each route locks with LockedHint, that activity keeps it
locked, and that a click asks for the password or, without one, enters.
The number is assigned at merge.

`0403-tv-services-answer-the-focused-app.patch` with `src/luma-shell-presentation/callerWindow.js`: the TV services apps talk to act for the focused application only. `callerWindow.js` takes the caller's process from `GetConnectionCredentials`, held by its pidfd and checked again after the lookups, and names it: a Flatpak by the `.flatpak-info` of its xdg-dbus-proxy, a Luma sandbox by AppPermissions1 `Identify` (asked by the unique name of the verified `luma-app-permissions.service` owner), a host program by its process or app scope. A sandboxed caller is matched only against the window's `get_sandboxed_app_id()`, exactly (case and all, only `.desktop` stripped); the window tracker's app and the window's process count for host callers only. Host callers are same-user trust, not a boundary: a host process can spawn into or move itself into another app's `app-gnome-*.scope`. `org.projectluma.Shell.Remote1.ShowQuickPanel` and `org.projectluma.Shell.Keyboard1.SetActionLabel` answer AccessDenied unless the caller owns the focused window and no Shell modal or Shell actor has the keys; `ClaimGamepads` keeps the claimant's identity, not its bus PID (a Flatpak's is the proxy's, so its claim never matched its window). Tests: `tv-input-policy.js` in %check; `tests/gnome-shell/tv-remote-callers/` (headless Shell). Shell .209.

`src/luma-shell-presentation/presentation.js`, `tabletTasks.js`, `handheldOptions.js`: in Tablet and Mobile a window whose application asked for fullscreen itself (Mutter 0049, `MetaWindow:client-fullscreen`; the Shell already places every window fullscreen, so the request changed nothing it could see) hides the status bar and the home gesture bar while it has the focus and Home is closed, and the status bar's compositing hold goes with it, so the game or video can scan out. A pull down from a 20 px band at the top edge (`peekPull()` in `layout.js`, through `StatusPulls`) shows both bars while it lasts and 3 s after, longer while a pull from them, Quick Options, the calendar or the notification lip is open. A request from a window in a side-by-side pair fills the screen with it. Leaving Tablet or Mobile keeps such a window fullscreen. On a Mutter without the property nothing changes. Test: `tests/gnome-shell/presentation/client-fullscreen-bars.js` (node).

`src/luma-shell-presentation/presentation.js`: in Mobile the status bar reserves the top edge as a strut and an ordinary window is maximized into the work area below it, its first buffer already configured at that size, so an application that draws nothing for the Shell (Viola, GTK and Qt apps) keeps its title bar, URL bar or toolbar out from under the status bar, whose pull takes every touch there. The transparent gesture strip reserves nothing (it takes no taps in Mobile; going home is a global swipe), so windows reach the bottom edge. A window whose application asked for fullscreen keeps it and the bars step aside as above; fullscreen the Shell gave a window earlier (in Tablet) becomes the work area; Android task windows, which inset themselves from `bars.json`, stay full screen. Tablet and Desktop are unchanged. `tests/gnome-shell/presentation/mobile-work-area.js` (gjs or node) checks the rule on stubs; `initial-configure.js` checks the first configure in a native session.

`0405-continue-offer-asked-again-when-a-session-arrives.patch` (ADR-055):
for a minute after unlock or resume, Connect Sync's `ContinueOfferChanged`
(another device's session arrived from the Hub) asks `GetContinueOffer`
again, so a device that woke before its network still gets the offer. The
device's own snapshot is read before the question, so one written while the
answer waits for the network doesn't hide the offer.

`0408-status-island-centred-on-40px-tiles.patch`: the status island's
controls take the island's 44 px content box instead of a fixed 50 px (the
two 25 px rows of a 45 px tile's island, before 0398); along a horizontal
shelf the slots ask no minimum height and the rows centre on the box, on
whole pixels. Before, the grid, the Well and its divider sat 3 px below the
island's centre and the divider ran 6 px past the box. The Well's row
(`LumaWellLayout`) spaces only children that take room: the zero-wide host
and an extension indicator that draws nothing no longer add 3 px each
before the divider. `src/luma-shell-presentation/launcherFolders.js` draws
the dock's folder tiles and All apps button at `DASH_TILE_SIZE` (they were
45 px in a 40 px row: 2.5 px low). Measured headless at scale 1 and 2.

`0409-universal-clipboard.patch`: Universal Clipboard (ADR-062).
`js/ui/lumaClipboard.js`, started by `LumaSession`, reads each new clipboard
copy (`MetaSelection::owner-changed`, `meta_selection_transfer_async`) and
hands text, images or the files it names to Connect Sync
(`PublishClipboard`); a copy carrying a password-manager or sensitive hint,
or made while a password app has focus, is never read past its formats. A
copy from another device (`ClipboardChanged`, `TakeClipboard`) is set with a
`MetaSelectionSourceMemory` in its most useful format when it is newer than
the last copy made here, waits for unlock, and is never shared back.
`tests/gnome-shell/clipboard/run.sh` runs it in a headless Shell.

`0410-background-fade-starts-after-the-first-draw.patch`: `BackgroundManager`
starts the wallpaper crossfade (same 1000 ms, `EASE_OUT_QUAD`) after the
frame that first draws the new wallpaper, not before it. That draw makes the
wallpaper's texture; for Luma's 6016x3384 wallpapers on a Raspberry Pi 5 it
blocked the Shell for about 930 ms while the fade's clock ran, so the fade
was over before a frame of it showed (a hard flip). The old wallpaper goes to
opacity 254 for that frame, so it stops culling the new one beneath it. On a
fast GPU the fade starts one frame later and is otherwise unchanged. The TV
home's backdrop uses the same `BackgroundManager`.

`0411-tv-login-screen-remote.patch`: in greeter mode `main.js` builds
`TvGreeter` (`lumaPresentation/tv.js`) when the device declares itself a
television (`tv` in `/run/luma/experience` or `/etc/luma-device-class`). The
greeter builds no Presentation, so TV posture never reached it and a TV
showing the login screen needed a keyboard and mouse. `TvGreeter` maps every
remote and gamepad onto the TV's keys (`TvInput`), gives the password field
the TV keyboard with a Sign In action key, gives the greeter's dialogs the TV
sheet (`TvDialogs`) and hides the pointer while the remote is in use
(`TvPointer`). Desktops and handhelds are unchanged
(docs/developer-platform/tv-mode.md, "The login screen").

`0412-tv-bar-status-cells.patch`: on a TV, Connect Sync's status cell and the
overlay cell are placed on the bar through `TvPresentation.addStatus()`
(`lumaPresentation/tv.js`) instead of being inserted into the weather | time
cluster at their desktop size (a 16 px glyph, about 12 px of ink at 4K). Their
glyphs take the weather glyph's size, each is a stop for the remote and OK
opens its TV page. `OverlayCell.setTvGlyph(px)` redraws its ringed icons at
that size; the TV's 16 px glyph and margin rules are gone
(docs/developer-platform/tv-mode.md, "Status on the bar";
tests/gnome-shell/tv-bar-status).

`0413-glide-keyboard-and-mouse-across-devices.patch` (ADR-063): the Shell
side of Glide, `js/ui/lumaGlide.js` and `data/theme/luma-glide.css`, after
the Design Center reference `mockups/glide/` (ff19e7b). While
`org.projectluma.Glide1` is on the bus, `Peers()` is non-empty, `GetOptions`
allows it (`use_others`) and the session is unlocked, a `Meta.Barrier` sits
on every monitor edge that lies on the layout's bounding box (the sides
luma-glide can arm), except the side it has armed (`StateChanged` armed or
away: its InputCapture barrier is there). Hits accumulate as the reference
says (px pushed within 700 ms ÷ 140, back to 0 over 180 ms once the push
stops) and draw the bulge in Cairo at the pointer: a glow of soft gradients,
no fill and no outline, repainted at most once a frame (hits only update p).
At p = 1 the picker opens,
modal: the card on that edge on a desktop (spring 420 ms, words after
140 ms), Continue's bottom drawer on a phone or tablet, the TV list in TV
posture; one row per peer with its class glyph (Prairie `lumaui-*`, the
Shell's `luma-sync-laptop` where Prairie has none), the device used last
first and focused. A row under the popped card takes the focus only once the
pointer moves. Arrows, Enter, OK and the pointer pick; Esc, Back, a click
outside or the pointer 160 px from the card close it. A pick calls
`Start(device, edge)`; "Connecting…" shows only after 150 ms; on success the
card folds into the edge (300 ms, ease-in), the pointer is warped onto that
edge at the pick's height and a Clutter virtual pointer pushes 2 px into
Mutter's capture barrier (again after 200 ms, up to three times, while the
state is still armed). An error closes the card and is logged.

The session rests in the notification lip: `NotificationLip.setStatus()`
shows a status in place of the count. A card still takes the lip and the
status returns after it; the status actor is kept across hover changes, and
the lip's tap, glow and buzz stand down while it shows. Desktop: "Using
<name>" with × or "<name> is controlling this" with Stop, 36 px, corners 14;
tablet: the lip card; phone: the lip card for 4 s, then a resting tab that
brings the card back. In TV posture the pill sits in the TV bar, left of the
clock. `Crossed` draws the same 56 px halo at both ends of a crossing: out
where the pointer leaves this device, in or home where it arrives. The halo
follows the person's enable-animations setting
rather than the Shell's inhibition, which is on for every live
RemoteDesktop session and so always on the controlled device. While the
state is away the Shell holds one `MetaCursorTracker` visibility inhibition:
Mutter's InputCapture keeps the pointer at the barrier but does not hide it.
Every other state, the name vanishing and a lock drop it, so the pointer
shows again where `Release` put it. A `Status()` reply is ignored when a
`StateChanged` arrived while it was in flight. Reduce motion
drops the spring, fold and slide. `Peers()` has no change signal, so it is
read again every 30 s while the daemon runs. Without the daemon there are no
barriers and nothing is logged; the Shell watches the name and starts when
it appears.

Tested headless on `localhost/luma-badge-test:215` with the overlay: the
Shell's luma-glide started 14 s after the Shell, a second luma-glide with a
headless Mutter as the peer, pushes, clicks and keys from a RemoteDesktop
virtual pointer and keyboard. Desktop dark and light, phone dark and light
and TV: push, pop, picker, arrows, Esc, moving away, connecting, crossing
(away), coming home, pushing straight through the armed edge, Stop, and the
controlled pill, tab and TV pill when the peer pushes in; each state
captured against the reference.

`0414-access-dialog-for-apps-without-focus.patch`: the system access dialog
(`org.freedesktop.impl.portal.Access`, used by the camera and microphone asks)
no longer requires the asking app to have focus. Stock Shell compared the app
ID with `WindowTracker.focus_app.id`, which threw a `TypeError` when nothing
was focused and refused any app in the background, so a windowless app never
got the ask. The host (empty ID) and the focused app ask as before; any other
ID must resolve to an installed app (`AppSystem` lookup of `<id>.desktop`),
and the dialog adds that app's name above the description when the portal's
text does not already contain it. An ID that does not resolve gets
`ACCESS_DENIED`. The sender is still limited to the portal backends, the
portal stores each answer, and one dialog shows at a time.

`0415-survive-losing-every-monitor.patch`: the Shell keeps running with no
monitor at all (a TV switched off or set to another input, the last display
unplugged) and lays out again when one comes back. The session snapshot is
not taken without a monitor (the session stays dirty and is written on the
next monitor), so the last real layout is kept; it used to read the work area
of windows that had no monitor, and Mutter's assertion aborted the Shell
(Mutter 0050 now returns an empty area instead). A login with no display
restores on the first monitor. The Shelf does no layout without a monitor; it
had kept a stale occupancy key, so it re-synced on every idle for as long as
the display was off. Beam is not sized without a work area. The presentation
(`src/luma-shell-presentation`: Tablet's side-by-side pair, the TV app
switcher and quick panel) waits for a monitor in the same way. Tested by
`tests/gnome-shell/monitor-hotplug/run.sh`.

`0418-nearby-quick-options-receive-card-and-progress.patch` (Nearby, ADR-059,
working name Hand): the Shell's part of sending to and receiving from devices
nearby (luma-nearbyd, `org.projectluma.Nearby1.Hand`). Quick Options gains a
Nearby control labelled with the current reach; its page holds the one choice
(Nobody, My devices, Contacts, Everyone for 10 minutes with its countdown), Ask
before receiving and the Settings link. An incoming offer is Connect
Sync's approval card (sender, what and how much, verified or not, preview,
Decline/Accept, Block): top centre on a desktop, a bottom sheet on a phone, x1.5
at the right on a TV. A transfer shows in the lip as Glide's pill with a ring
(the lip card and tab on a phone); done is a banner with Show. Quick Options now
keeps toggles added after its surface is laid out (they were dropped by a
refused insert) and makes them round controls (`OptionsSurface.adoptToggle`).
The Experience picker is the exception: it goes through addItem for its detail
page but is footer text, so the presentation marks it `_lumaFooterControl`
before adding it, adoptToggle skips marked items, and `setModePicker` returns a
slot adopted earlier (round look undone, slot dropped from the grid). Tested by
`tests/gnome-shell/presentation/options-mode-picker.js`.
A round control hides the native chevron key, which was a menu toggle's only
way into its menu (Tiling's layouts and editor, Do Not Disturb's and Battery
Saver's menus): a click on the disc switches. `roundControl` gives such a
toggle its name and a chevron under the disc as one button
(`lumaui-round-disclosure`) that opens the menu; the disc keeps switching, and
Tiling's page header switch turns tiling on and off. Tested by
`tests/gnome-shell/presentation/options-menu-toggles.js`.
Nothing shows until the service is on the bus. tests/gnome-shell/nearby-surfacing
runs every surface in a headless Shell against a stand-in for the service.

`0450-nearby-quick-options-says-who-can-send.patch`: what Quick Options ›
Nearby says and sets is `src/luma-shell-presentation/nearbyModel.js`: the state of
`org.projectluma.Nearby1.Hand` (luma-nearby-hand, which receives the files and
passes the choice on to Beam) and the words of Settings › Nearby. Only saved
devices count as My devices and Contacts; Beam still open to more, and no saved
device, are said under the choices. Use a code is left out until a code can be
typed somewhere. `%check` runs the model against the real service, with three
made-up devices that try to send: `src/luma-nearby-hand/tests/who_can_send.py`
with `tests/gnome-shell/nearby-who-can-send.js`. The words are held to
`src/luma-nearby-hand/data/who-can-send.json`, as Settings' are.

`0417-beam-page-island-approval-card-and-room-code.patch`: the Beam UI
(ADR-060 §4, §6) on `org.projectluma.Beam1` (luma-nearbyd). Quick Options'
Beam tile opens the Beam page: your devices first, then Nearby, one row per
screen with its modes or "Media only"; choosing a screen opens its modes in
place, One app lists the windows (never a window hidden from capture), and a
screen that asks for its code shows the code wells. While beaming the page
starts with the Now well (the modes without reconnecting, Sound, Stop), the
Shelf shows the Beam island (Pause, Stop; its name opens the page above it)
and the phone shows the lip card for 4 s, then the resting tab. The page
holds discovery only while it is open. A receiver gets the approval card
(Connect Sync's card; verified or not), the TV its room code sheet and the
bar pill while something is beamed to it; notifications are silenced while
beaming, and a password prompt pauses the session. The Cast tile and
indicator hide while Beam1 is on the bus. Tested by `tests/beam-ui/run.sh`
against a mock Beam1; lumaui-conform scenarios `beam-shell` and
`beam-shell-tv`.

`0419-blur-radius-is-the-css-blur-length.patch`: `ShellBlurEffect:radius` is
CSS `blur()`'s length, the Gaussian's standard deviation in actor pixels. The
Shell halved it, so radius 28 blurred like CSS `blur(14px)` and LumaUI spec
values came out at half strength. The copy is halved until the pass sigma is
at most 6 texels (the old bound of radius 12), so the passes take the same
taps at one more downscale step. Quick Options takes its blur and saturation
from the kit's `pop` material (`config/shared/design-tokens.d/shell-materials.json`,
generated into `lumaPresentation/materialTokens.js`): blur 28, saturate 1.5,
instead of the hand-set radius 36 and saturation 1.2.

`0421-box-shadow-paints-only-outside-the-border-box.patch`: St painted the
whole blurred box-shadow, including under the element, so a translucent
background showed its own shadow through it and the surface came out darker
than the same CSS in a browser (a `0 24px 60px -24px` shadow under a 50 %
fill: 26/255 mean difference inside the box). Outer box-shadows are now
clipped to outside the rounded border box, as in CSS: the box-shadow pipeline
carries the actor-local position as layer 1's texture coordinates and its
fragment snippet scales the shadow by the outside coverage (per-corner radii,
one device pixel of anti-aliasing). Shadow slices wholly inside the border box
are not drawn. Inset shadows are unchanged. Tested by
`tests/gnome-shell/st-box-shadow/run.sh` against a browser render of the same
CSS.
The dark Quick Options and floating island fills had been lowered to make up
for the shadow underneath; with it gone they take the kit's values again
(`src/luma-shell-presentation/optionsSurface.css`: `.86` and `.78`, held to
`shell_material.*.fill_dark` in `config/shared/design-tokens.d/shell-materials.json`
by `tests/unit/test_shell_material_fill.py`).

`0422-glide-controlled-device-hides-the-pointer-it-left.patch` (ADR-063, on
0413): only the controlling device hid its pointer (state `away`). On the
controlled device the pointer luma-glide injects stayed drawn where it left
after the pointer crossed back, a held Esc, Stop or the fail-safe: the
session stays `controlled` there and nothing inhibited the cursor.
`js/ui/lumaGlidePointer.js` (`PointerPolicy`, no gi imports) holds the rule
for both ends, the device that does not have the pointer hides it: on
`Crossed` `out` while `controlled` the Shell inhibits cursor visibility until
`Crossed` `in` or `home`, or until this device's own pointer moves
(`MetaCursorTracker::position-invalidated` to a new position more than
150 ms after `out`, so Glide's last injected move does not count), also after
the session ends. A lock or luma-glide leaving the bus shows it at once. The
same module runs on desktops, phones and TVs. Tested by
`tests/gnome-shell/glide-pointer-policy.js` in `%check`.
`0423-hop-devices-auth-and-host-indicator.patch` (Hop, working name): the
Shell's part of opening the screen of one of the person's own devices
(luma-hop, `org.projectluma.Hop1`, docs/hop/api.md and docs/hop/shell.md).
Quick Options gains a Devices pill whose page (on a phone, Continue's bottom
drawer as 0417 opens Beam's page there, so 0423 follows 0417) lists the
account's other devices from Connect Sync, each with where it is and, opened in place, its
verbs: Hop in, Glide and Beam to, each only when it can work. Glide's card
gets Hop in at each row's end (Tab or the right arrow; the row stays Glide),
search finds a device by name, Hop in starts the viewer
(`luma-hop-viewer --device <id>`, which connects and asks for the password),
and the host shows "Being viewed from <device>" with Stop in the lip, ahead of
Glide's pill, plus a resident notification. `NotificationLip.setStatus()`
takes an owner and a priority. Nothing shows until luma-hop is on the bus.
The Hop in glyph is Lucide's screen-share (ISC, `vendor/lucide-shell-hop`) as
`luma-hop-screen-share-symbolic`.
tests/gnome-shell/hop-surfacing runs every
surface in a headless Shell against stand-ins for Connect Sync, Glide and
luma-hop and checks what each service received.
`0424-glide-offers-nothing-while-hop-hosts.patch`: Glide offers no device
while another device has Hopped in (an active incoming session in luma-hop's
`Sessions`). Before, the viewer's pointer at an edge of the hosted screen
popped Glide's picker there, listing the viewer itself (Glide's peers and
Hop's sessions share the Connect device id). `offeredPeers()` in
`lumaGlidePointer.js` is the one rule behind `Glide.peers`, the barriers, the
picker and `glideTo()`; `lumaHop.js` calls `Glide.hostingChanged()` when its
incoming sessions change, which closes an open picker and drops the barriers.
Tested by `tests/gnome-shell/glide-pointer-policy.js` in `%check` and the
hosting checks in `tests/gnome-shell/hop-surfacing`.

`0425-window-corners-leave-gtk-frames.patch`: window corners leave GTK-drawn
frames alone. GTK 3 and GTK 4 draw the LumaUI frame themselves (corners and
the whole shadow stack: gtk4 0002, the GTK 3 Luma theme and its Flatpak
extension), but only processes that loaded libadwaita were left unmasked, so
the shader replaced every other GTK window's shadow with its two-layer
elevation (a 1px rim and a few pixels of shadow). `framesItself()` in
`lumaWindowCorners.js` now counts libgtk-3 and libgtk-4 too, unless the process
also loaded an engine that draws its own windows and uses GTK only for dialogs
or theming (Chromium, Electron and CEF by their ICU data and .pak resources,
Gecko, Qt, Java), which keeps the mask. Tested by
`tests/gnome-shell/window-corners/first-commit.js` in `%check`.
`0426-dock-menu-first-party-background-always-allowed.patch`: the dock
menu's Run in the Background row has no switch for Luma's own apps.
luma-background marks their agents `system` (always allowed, `SetAllowed`
cannot turn them off); `BackgroundActivityItem.update()` reads that key,
hides the switch and shows a plain "Always Allowed" label, and the row is
neither reactive nor focusable. Agents without the key keep the switch.
Checked in the packaged verification of `build-gnome-shell.sh`.
`0427-glide-every-outer-screen-edge.patch`: every monitor side no other
monitor shares is a Glide edge, not only the sides on the layout's bounding
box. Monitors at different heights (modes or scales) sit offset from each
other: with three, the middle one had no edge and the outer ones lost their
tops or bottoms. `outerEdges()` moves to `lumaGlidePointer.js`; barriers end
on their side's last pixel, a pick warps onto its own edge, and luma-glide
arms every outer edge on the picked side by the same rule
(`src/luma-glide/src/edges.rs`). Tested by
`tests/gnome-shell/glide-pointer-policy.js` in `%check` and by
`EDGES=1 tests/gnome-shell/hop-surfacing/run.sh` (three virtual monitors at
1.0/1.0/2.0 and 1.0/1.25/1.5).

`0428-quick-options-bluetooth-pairing-stays-in-its-sheet.patch`: tapping a
nearby device no longer closes the Bluetooth sheet, which cancelled the
pairing while RegisterAgent was in flight and left that agent registered in
BlueZ (one per sender), so every later tap failed with AlreadyExists. Once
RegisterAgent is sent the agent is always unregistered, and an AlreadyExists
reply is replaced by unregistering and registering again.

`0435-power-button-every-session-mode.patch`: one power button for every
presentation and session mode, built by main.js outside the Presentation (the
greeter-only button of 0337 and the Presentation's handheld one are gone). A
short press sleeps: a laptop or desktop suspends through logind
(`Suspend(false)` after `CanSuspend` is `yes` and no `sleep` block inhibitor
is held), else it locks and turns the screen off; a tablet or phone
(`/etc/luma-device-class`, hostnamed's tablet/handset chassis, or the tablet
and phone presentations) locks and turns the screen off at once, so
double-tap-to-wake keeps working and the idle policy decides on suspend. A
press while the screen is off wakes it; presses during and 1.5 s after a
resume are ignored. The grab carries `TRIGGER_RELEASE`, so Mutter reports the
release (`accelerator-deactivated`): held for 1 s the key opens the power menu
(Power off, Restart, Sleep, Lock; Lock not on the lock or login screen; Cancel
has the focus). Power off and restart go through `SystemActions`, so
gnome-session's end-session dialog still shows its countdown and any
application holding the session up (gnome-session 50 has no dialog-free
request).
`power-button-action` is read on each press: `suspend` (Sleep, the default) as
above, `interactive` the power off dialog (screen off on the lock screen),
`hibernate`, `nothing`. gsd-media-keys no longer takes the key
(`power-static=@as []` in the luma and gdm dconf databases) but keeps logind's
power-key handling inhibited. Where `luma-power-key-broker` reads the PMIC key
it owns `org.project_luma.PowerKeyBroker` and the Shell leaves the key alone.
Decisions are in `powerButtonModel.js`, tested by `power-button-policy.js` in
`%check`; the packaged verification checks main.js and the model.

`0436-handheld-full-screen-window-square-corners.patch`: on a handheld in
portrait, a window covering the whole work area is the screen and keeps square
corners (`fillsHandheldScreen()`, used by the mask and `windowCornerRadius()`).
The status bar above it takes the app's top colour
(`src/luma-shell-presentation/presentation.js`: `_tintsStatus()` and
`_tintFrom()`, read in the same `pick_colors` capture as the ink, from the
app's top row just under the bar); rounded corners would cut notches of
wallpaper into that seam. Android task windows, a client fullscreen and Home
are unchanged. Tested by `tests/gnome-shell/presentation/status-ink-capture.js`
and `tests/gnome-shell/window-corners/first-commit.js`.

`0437-osk-before-input-sources.patch`: the on-screen keyboard is built even
when there is no current input source yet. The sources load asynchronously,
and the greeter enables the keyboard on its first touch; if that came first,
`KeyboardController.getCurrentGroup()` read `id` of null, the keyboard was
never created and every later touch failed the same way. It uses the `us`
group and plain text until `current-source-changed` brings the real source.

`0438-session-reopen-apps-choice.patch`: `org.projectluma.session`
`reopen-apps` chooses which apps the login restore (0392) reopens: `all` (the
default, as before), `native` (everything except Android apps) or `android`.
`reopen-windows` stays the switch for the whole restore. The windows of the
apps not chosen are left out before the restore starts, so they are neither
launched nor reported as missing or late. An Android app is one whose desktop
entry has `X-Luma-Android=true`; an app that is no longer installed counts as
native and is still reported as not installed. Continue is not affected.
Settings shows the choice under "Reopen windows after restart"
(gnome-control-center 0132).

`0440-move-windows-between-desktops.patch`: a held window goes along to another
desktop. `windowCarry.js` (from `src/luma-shell-presentation`) reads touchpad
swipes, extra touches and the desktop shortcuts with a Clutter event filter that
exists only while a window is dragged, because Mutter's drag keeps them from the
stage, and feeds them to the desktops' own swipe. The held window stays above the
sliding desktops under the pointer. Pushing on against the outer edge, measured
with pointer barriers, shows the next desktop and then goes there once; a finger
rests there instead. `windowCarryModel.js` holds the thresholds, set so that a
throw to the edge (which tiles) never goes. A swipe also carries a window whose
title row is pressed but not moved yet, and one whose tap-and-drag the swiping
fingers just ended. Minimized windows open on the desktop in use, with their
dialogs; visible ones are gone to as before. The switch takes no modal grab while
a window is held, or it would swallow the release. Desktop mode only. Not
possible: a click with the finger above the three that swipe, since libinput then
reports pointer motion and no gesture. Tested by `tests/gnome-shell/window-carry.js`.

`0429-brightness-ignore-own-write-echo.patch`: with Automatic Screen
Brightness on, dragging the brightness slider made the backlight jump between
the slider position and a brighter level. mutter re-reads the sysfs backlight
after each write and reports the value as the new target, also while a later
write is in flight; the shell took it for a change made by the system, copied
it into the slider and applied the auto brightness bias a second time. The
shell now remembers the values it wrote in the last second and ignores a
read-back of one of them; other values still reach the slider. Applies after
0278. Upstream: gnome-shell issue 9463 (open; merge request 4467 depends on an
unmerged rewrite).
Test: none in %check; tried on a POCO X3 NFC with and without it (64 versus 5
direction reversals over six slider drags).

`0430-keyboard-open-without-rest.patch`: the on-screen keyboard waited 300 ms
after a text field took the focus before it showed, on the phone's own screen
only. The focus and input-panel handlers call open(Main.layoutManager.focusIndex),
but Keyboard.open() takes a boolean "immediate" (since GNOME Shell commit
c62177e66, 2021), so monitor 0 passed false and started the rest timer while
monitors 1 and up opened at once. The handlers now pass true. close() keeps its
rest time. Upstream: merge request proposed to GNOME Shell.
Test: none in %check; tried on a POCO X3 NFC with and without the focus-path
line (702 to 734 ms to the last frame, with a 275 to 300 ms freeze, versus 409
to 420 ms).

`0431-introspect-answers-luma-vitals.patch`: `org.projectluma.Vitals1` may
call `GetRunningApplications`, so luma-vitals' memory policy knows which app
is in use. The spec conflicts with luma-vitals before .21, which marks that
app `ManagedOOMPreference=avoid` while uresourced 0.5.4 runs: a loop that
keeps the user's service manager busy. Checked in the packaged verification
of `build-gnome-shell.sh`.

`0445-battery-level-unknown.patch`: UPower reports 0% for a level the kernel
can't read. The status area shows the missing-battery icon without a number
then, and the full menu says the level is unknown.

`0460-dock-battery-percentage-in-full.patch`: the status slots in the Dock are
a grid of equal 26 px cells (`src/luma-shell-presentation/statusGrid.js`). A
slot takes one, or as many whole ones as its widest value needs: the battery
with its percentage takes two, measured from "100%" as the person's language
writes it, so nothing moves between 0 and 100. Past eight cells the last slots
give way to "+N"; camera, microphone and battery never do. The Dock measures
the island again when the slots change, not only when the clock does. The glyph
follows level and charging, as on the phone (`statusGlyph`), and is left out
without a battery. While the Dock shows the number, Quick Options' header says
the time left instead of repeating it. Test: `tests/shell-surfaces/status-grid.mjs`.

`0448-camera-monitor-remove-the-hooks-once.patch`: the camera monitor
(`ShellCameraMonitor`) disconnects from PipeWire when the connection breaks,
and once more when the Shell ends. If PipeWire was not back by then (it tries
again after 5 seconds), it wrote into the freed registry and core, and the
Shell crashed on whatever had that memory. Upstream has the same code
(25 December 2026).

`0449-gvc-keep-trying-while-the-server-is-away.patch`: the mixer behind the
volume controls gave up when the sound server was still away at the first
retry, five seconds after it was lost, and the volume stayed gone until the
next login. It happens when the server's address is given (`PULSE_SERVER`).
Settings has the same fix (`gnome-control-center` 0168). Test:
`tests/gnome-shell/sound-server-away`.

`0451-application-files-onto-applications.patch`: application files dropped on
the dock's Applications (on the desktop the All apps button) go to
`RequestInstallFiles` on `org.projectluma.ApplicationInstaller2`, and Valet
asks about each. Taken only when every file is a regular file with a name
Valet installs; anything else ends there without an effect. Folders are still
pinned. Tests: `tests/gnome-shell/file-drag-policy.js`, and
`tests/unit/test_application_file_types.py` for the type list.

`0452-missing-favorites-keep-their-place.patch`: pinning, unpinning and moving
an app wrote back only the pins on show, so an app that was missing just then
lost its pin. The list keeps it after the app it followed. Test:
`tests/gnome-shell/missing-favorites.js` in %check.

`0453-valet-asks-open-apps-to-close.patch`: `GetMonitorApplications` and
`RequestMonitorQuit` answer Valet and Depot's host service as well as Monitor, so
an open app is asked to close before it is removed. Test: `tests/gnome-shell/monitor-introspection.js`.

`0480-only-the-allowed-over-the-lock-screen.patch`: while the session is locked,
every child of `uiGroup` that isn't allowed over the lock screen stands under
it (`js/ui/lumaShield.js`, held by LayoutManager), and goes back to its place
afterwards. What belongs there says so with `allowOverShield()`: the panel,
dialogs, the keyboard, on-screen displays, notifications, a phone's status bar,
the choice of input source, Ctrl+Alt+Tab, the screenshot tool. What takes the
keyboard while it is locked has to be on that list, or it takes it unseen.
The notification lip's `updated` handler no longer returns a value: `true`
ended the signal, and nothing connected after it heard that the screen locks.
`screenShield.js` notes in the runtime directory that it is locked, and a
session that gdm signs in again after a crash (gdm 0003, automatic sign-in only)
comes back locked.
An open Dock folder closes when the screen locks. Test:
`tests/gnome-shell/locked-screen.js` in %check.

`0481-a-replaced-password-check-stays-out.patch`: the lock screen begins a
password check when it appears and again when the session is reported idle. A
first check whose channel to GDM was open already went on after the second had
begun and took its place with a closed channel; the password got no answer and
the prompt kept its spinner. Every await in `js/gdm/util.js` is followed by the
question whether its check is still the current one, and a channel that closes or
any other error begins a new check instead of leaving the prompt waiting. GNOME
50 has the fault; 51 rewrote these files (`userVerifier.js`,
`authServices.js`), with the same open question after its first await. Drop this
with GNOME 51 after looking at `begin()` there. Test:
`tests/gnome-shell/unlock-check.js` in %check.

`0482-the-calendar-icon-shows-today.patch`: the icon of the calendar had its
date painted in and said "SUN 27" every day. `js/ui/lumaCalendarIcon.js` writes
today's weekday and day into the icon theme's drawing, which names their places
(`class="calendar-weekday"`, `class="calendar-day"`, from
`assets/icon-theme/tools/size-icon-family.py`), and gives it to the application
with `shell_app_set_live_icon()`; everything that shows a `ShellApp` follows. The
top bar's `GnomeDesktop.WallClock` renews it. The result is a file in
`$XDG_RUNTIME_DIR/gnome-shell`. The drawing itself shows a month without a date,
which is what applications such as Filer show. Test:
`tests/gnome-shell/calendar-icon.js` in %check, with the theme's own drawing.

`0483-connect-sync-approval-card-steps-aside.patch`: Approve on Connect Sync's
card asks for the password in a dialog that a 1280x800 desktop showed under the
card. The card is hidden while it is open and is back when it was cancelled.

`0484-the-screenshot-preview-in-the-hand.patch`: the screenshot preview is moved
by the Shell, under the pointer or finger from the first pixel, and
`js/ui/lumaFlick.js` says what letting go means. One rule for every direction:
momentum (speed x 500 ms) gives the place it would come to rest; mostly off the
screen, or further than its own size, it was thrown and flies on that way at the
hand's speed; anything else springs back starting with that speed. Speed is the
slope through the last 80 ms, fades while the hand rests, and what the screen's
edge stops doesn't count as rest at once. It can be caught in flight. It has the
pointer grabbed while it is held: on a slow frame the pointer is already over the
window behind it, and that window would get the movements. Slow, over
a window or a dock tile, it is offered as a file through `lumaFileDrag.js`
(Mutter 0031) with the preview itself as the picture; fast again, it is taken
back. That removes `luma-capture-drag` (0144): its window took the press, a drag
began 8 px later with another picture, and only a mouse could throw.
`lumaFlick.js` knows nothing of the Shell and is meant for whatever else can be
flicked away. Tests: `tests/gnome-shell/flick.js` in %check (440 made-up hands;
`--compare` shows the rule before), `tests/gnome-shell/capture-thumbnail/`.

`0485-flicks-that-never-counted.patch`: a flick down on the Continue drawer puts
it away, and a flick up on a card in the window switcher asks its app to close
(`lumaPresentation/switcherDrag.js`, no patch). Both compared
`Clutter.PanGesture.get_velocity()`, which is pixels per millisecond, with 600,
so only the distance counted. They ask `lumaFlick.js` now (`FlickAway`), as the
screenshot preview does. `tests/gnome-shell/flick.js` tests it and refuses that
comparison in both files.

`0488-seal-says-what-my-devices-asks-for.patch`: Seal's table (0146) has the two
questions of My devices (`org.projectluma.files.*`, luma-device-files): showing
this computer's files on the person's other devices, and opening theirs after a
restart. They asked for "administrator access". Independent of 0486. Test:
`tests/gnome-shell/seal-conversations.js`.

`0490-my-devices-who-uses-files-here.patch`: while another device of the person
uses files here (`org.projectluma.Files1`, luma-device-files), the lip says which
one, with Stop; `js/ui/lumaDeviceFiles.js`. On a phone it is a card that becomes
a tab after six seconds. Nothing is drawn without the service, and the Shell
never starts it.
`0489-the-wallpaper-at-the-size-of-the-screens.patch`: needs Mutter 0079, which
loads a background at the size the monitors can show. `background.js` waits for
the image its `Meta.Background` uses (`load_image`) instead of loading the file
through the cache; `layout.js` makes the background actors for changed monitors
before it destroys the old ones, so the picture in memory stays on screen until
the one for the new monitors is there. Test: `tests/gnome-shell/wallpaper-size/`
(sizes per style, SVG, broken and transparent files, a 4K monitor that comes
and goes with a colour check all the while, a file that changes).

`0496-a-drag-ends-when-the-screen-locks.patch`: an icon held with the mouse hung on
the pointer after the unlock, because the lock took the release. Drags of
`dnd.js` and of the Dock's folders end with the lock.
Test: `tests/gnome-shell/drag-at-lock/`.

`0498-power-off-asks-during-a-call.patch`: Power Off and Restart say "You're on a
call. Power off anyway?" and wait for the answer; a yes has the call guard's lock
let go (`org.projectluma.CallGuard1`, luma-guards). Nothing changes without that
service. Test: `tests/gnome-shell/power-off-in-a-call/`, with the real guard.

`0500-sleep-asks-during-a-call.patch`: Sleep in the power menu asks the same
question. It asked for an administrator's password during a call, because the
session manager passes the guard's lock over. Same test.

`0503-the-first-tap-on-a-button-counts.patch`: with the on-screen keyboard open,
the first tap on a button only closed the keyboard. The button takes the focus as
the finger goes down, the keyboard closed at once, and the window grew or slid
away from under the finger. The keyboard waits for the finger to lift now, three
seconds at most; the hide key and locking don't wait. Touch only: the press of a
mouse on a window does not pass through the stage. Test:
`tests/gnome-shell/keyboard-touch-hold-policy.js` in %check.

`0495-an-automation-script-is-there-before-the-start-up.patch`: only for tests.
The script of `--automation-script` is loaded before the start-up begins. It was
loaded during it, and a start-up that was over first left the script waiting for
`startup-complete` for ever (seen in half the runs of `wallpaper-size`).
`0494-every-app-in-sight-on-a-small-screen.patch`: where the dock and what is
beside it don't fit on their edge, the dock's icons and folders get smaller
together, from 40 px to 32 at the least (`Shelf._fitDock`). From there the pinned
apps scroll and the open ones that aren't pinned stay at the end
(`_syncDockTail`); a pinned app that comes to the front is scrolled to, once. The
status, the clock and the dock's depth keep their size, so no window moves.
Nothing changes under the pointer. The button for all apps
(`src/luma-shell-presentation/launcherFolders.js`) is before the scrolling row
now, not in it. Test: `tests/gnome-shell/dock-scroll/`.
