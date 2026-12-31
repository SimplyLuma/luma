# GNOME Control Center downstream patches

Luma carries two narrow presentation patches against Fedora 44's
`gnome-control-center-50.4-1.fc44` source package. It does not rename schemas,
change stored values, or remove either choice.

The patch:

- places **AM / PM** before **24-hour** in Date & Time;
- places **Natural** before **Traditional** in both mouse and touchpad settings;
- updates the natural-scroll bindings so each visual choice still writes the
  behavior named on screen.

The second patch adds a **Gestures** group to Touchpad Settings. It documents
GNOME Shell's native three-finger swipe-up and horizontal workspace gestures;
it does not reimplement, intercept, or pretend to configure those gestures.

The source RPM SHA-256 is
`fc442778b5bcd623ad4ab075f32bdb5cb201e4f66d072b1b5e96f16a3fe2aeb0`.
GNOME Control Center remains GNOME Control Center and retains its upstream
license and identity. See `docs/research/component-ledger.md` for the full
credit and maintenance record.

Settings shared-native corrective candidate (2026-09-05): patches 0003–0004
preserve all upstream panels, schema/backend bindings, About, Help, shortcuts,
search, and deep links. The shell opts into libadwaita's shared preferences,
navigation, titlebar and sibling-island roles. SearchEntry remains visible;
native query filtering, Enter, Escape, type-ahead and Ctrl+F are retained.
The existing 550sp adaptive breakpoint remains; row height is a minimum and
translated labels wrap. This requires the matching libadwaita stack through
0030 (canonical release 40). The wrapper supports the same aarch64/x86_64
source and retains its native build cache with --noclean.

Validation uses the maintained source and settings-parity test harnesses;
the integrated candidate pins use the matching preview20260905 suffix. These are corrective
candidates: no pixel-parity, physical-device or full lifecycle acceptance is
claimed. No Settings capability has been removed.

Follow-up5 adds0005: center the real navigation GtkGrid within the shared row,
and let the shared application identity expose the same three menu actions via
GtkApplication's native menu model. No panel/backend/schema changes are made.
The native search field consumes the corrected Adw41 shared class selector.

`0014-luma-background-activity-page.patch` (ADR-033) adds **Settings › Apps ›
Background Activity**: every app with a background agent, its switch, state,
memory, when it last ran, what it is for, when it starts, and Stop Now, read
from and changed only through `luma-background`
(`org.projectluma.Background1`). Turning off an essential app asks first and
says what the person will miss. The new page file is Luma-authored and, like
the files it joins, GPL-2.0-or-later. Release `1.luma.15.preview20260915.1`.

`0015-luma-sound-new-devices-and-network-outputs.patch` (ADR-032) is the
audio-policy Sound panel patch, renumbered from `work/audio-policy`'s 0014 and
regenerated on top of 0014 Background Activity (its hunks applied unchanged):
the Output Device list leaves out outputs PipeWire's discovery modules create
on their own unless one is in use, and a New Output Devices group binds the
`org.projectluma.audio-devices` settings (hidden without luma-audio-policy).

`0016-luma-cast-settings-page.patch` (ADR-034) adds **Settings › Displays ›
Cast**: Silence Notifications, Sound and Allow Screens That Connect Directly
bound to `org.projectluma.cast` (shipped by luma-cast), and Remembered Screens
from `org.projectluma.Cast1` with pin and Forget. `gnome-control-center display
cast` opens it directly; the Shell's Cast Settings item uses that. Without
luma-cast the page says casting isn't available.

0014, 0015 and 0016 together were release `1.luma.16.preview20260915.1`, which
supersedes .15. `1.luma.17.preview20260916.1` drops the "Ask Before Using" row
from 0015: luma-audio-policy 1.luma.3 never asks about output devices. The render harness is `tests/gnome-control-center/cast-settings/`.

`0017-luma-about-names-luma.patch` (ADR-040) makes **Settings › About** name
Luma: the logo comes from os-release `LOGO` (the spec no longer passes
`-Ddistributor_logo`; with `LOGO=luma-logo` About asks the icon theme for
`luma-logo-text-dark`, `luma-logo-text`, `luma-logo-dark`, `luma-logo` at 192 px,
all shipped by luma-logos in hicolor), the Support GNOME / Donate group is gone,
and System Details drops the GNOME Version and Windowing System rows. The OS
name is os-release `PRETTY_NAME` exactly ("Luma (Prairie, Beta 0, Nightly
20260916)") in About, System Details › OS Name and the copied report; the build
is the OS Build row (`IMAGE_VERSION`, else `BUILD_ID`, hidden when neither is
set). Release `1.luma.18.preview20260916.1` added it with a luma-update
`BootedVersion` overlay; `1.luma.19.preview20260917.1` removes that overlay.

`0018-luma-device-name-static-slug.patch`: **About › Device Name** sets the
pretty hostname to what was typed and the static hostname to its lower-case
slug, at most 63 bytes ("Nick’s ThinkPad" -> `nicks-thinkpad`); a name with no
host name form keeps the current static hostname instead of `localhost`. The
spec's `%check` runs upstream's `test-hostname`, which gains that case. Release
`1.luma.19.preview20260917.1`.

`0019-luma-about-legacy-os-release.patch`: images from before release names
(os-release `ID=luma` without `LOGO` or `VERSION_CODENAME`, `PRETTY_NAME="Luma
1.0"`) get `luma-logo` as the logo, and the OS name switches from `PRETTY_NAME`
to luma-update's `BootedName` when it starts "Luma (". The same name switch
applies without `IMAGE_VERSION` (luma-release's own os-release, "Luma (Prairie,
Beta 0)", layered on an older image; release `1.luma.21.preview20260917.3`). An
image's own os-release (`VERSION_CODENAME` and `IMAGE_VERSION`) shows
`PRETTY_NAME` and makes no D-Bus call. Release `1.luma.20.preview20260917.2`
added the patch.

The About render harness is `tests/gnome-control-center/about-release-name/`:
`container-render.sh DIR` (DIR/rpms holds the candidate Settings and the
image's toolkit, icon theme and luma-logos) renders About and System Details in
light and dark at 1x and 2x against a nightly os-release and a real hostnamed,
checks the hicolor icon cache lists the `luma-logo` names, and sets Device Name
to "ThinkPad", a name over 63 bytes and "Nick’s ThinkPad", printing what
hostnamed stored.

`0021-luma-mouse-trackpoint-page.patch`: the **Mouse & Touchpad** tab and
page GNOME calls "Pointing Stick" are "TrackPoint", and the page opens with
"The small pointer control in the middle of your keyboard." "Pointing Stick
Acceleration" is "Acceleration", the info text names the TrackPoint, and the
panel's search keywords gain "TrackPoint" and "Pointing stick". The page keeps
its controls and still appears only when a pointing stick is present. The
spec's `%check` greps the compiled page and desktop file for the new strings.
Release `1.luma.23.preview20260918.1`.

`0022-luma-dash-allow-free-placement.patch`: "Allow free placement" in the Dash panel's Shape group (shell-state `shelf-free-placement`, shown only when the schema has it), and the "Quick controls on right" switch removed: the order of the clock and the quick controls is set by arranging the islands.

`0023-luma-dash-span-and-float-follow-islands.patch`: without islands the Dash is one full-length bar per edge (Shell .119), so Span full edge is insensitive and says so, Float outer edges stays available, and the preview draws the full bar. Since .26 the switch then shows On ("Always on when islands are off") without storing it; the stored choice returns with islands.

`0026-mouse-Scroll-Speed-for-the-mouse-and-the-touchpad.patch`: a **Scroll Speed** row in the Mouse section and in the touchpad's Scrolling section, styled like Pointer Speed (Slow…Fast) with a reset button that is available when the speed is not the default. It binds `org.projectluma.peripherals.mouse`/`.touchpad` `scroll-speed` (shipped by Mutter 0019); the slider runs over log2 of the stored multiple so the middle is exactly 1.0, and the rows hide when the schema is missing. `%check` requires both rows in the built UI and runs the three mapping tests in `panels/mouse/test-scroll-speed.c`.

`0066-settings-use-shared-device-identity.patch` removes the two local copies of
phone detection. Window navigation and page anatomy now ask
`luma_ui_mobile_form_factor()`, including the composed handheld identity.
The old checks selected desktop navigation on an ARM handheld and requested
396 pixels from a 360-pixel Wayland output, causing a compositor protocol error.
The regression checks handheld identity, desktop identity and the explicit
presentation override. Runtime validation uses shared toolkit commit
35dc1549c6870c84d14e21b4b53af39f3b7dda26. Candidate package release
1.luma.40.mobile20261002.1 is not promoted: production RPM, matching platform
package, composition and physical-device gates remain open. The package builder
also now copies the already-declared 0060–0065 patches and this patch.

`0067-settings-open-handheld-destination-list.patch` keeps a normal handheld
launch on the Settings destinations. The live application previously pushed
Wi-Fi immediately after constructing its list-first window. Explicit panel
requests continue through the existing command-line route; desktop startup
still opens Wi-Fi. The actual ARM/Wayland launch is checked at 360 × 800,
without a fixture model or presentation override.

`0068-settings-native-session-identity.patch` lets the default Luma-native
application start independently of `XDG_CURRENT_DESKTOP`; its native service
adapters own availability. Explicit `LUMA_SETTINGS_LEGACY=1` retains the
upstream GNOME-only gate. The main Settings desktop entry follows that scope;
panel desktop entries, backend schemas and permission boundaries stay intact.
Candidate `1.luma.40.mobile20261002.2` adds a packaged `%check` which runs the
actual binary's `--list` across seven session identities in both modes and
checks the main launcher's visibility in four fresh processes. The same check
is available at `tests/gnome-control-center/session-identity/check.py`.
This remains disposable preview validation; composition, cold boot, upgrade,
rollback and physical acceptance remain release gates.

`0069-settings-retain-decoded-artwork.patch` keeps a bounded per-view cache of
local decoded artwork through unrelated owner updates. Both Appearance and Shelf
previously replaced wallpaper previews with blank pictures on every refresh.
The cache key includes resolved path, size, modification time and inode; replaced
files and requested resolutions invalidate it. Superseded decodes may warm the
cache, never paint an obsolete widget. Native tests exercise twelve actual page
rebuilds on both pages before decode callbacks and verify replaced-file/size
invalidation. The original decoder fails the new page-refresh test; six focused
native checks pass with the fix. Fresh packaged/display acceptance remains open.

`0070-settings-dark-first-appearance.patch` presents Dark before Light and
uses the mode ID for selected/accessibility state. Actual native appearance
checks retain saved Light and exercise Dark-to-Light switching; the previous
Light-first source fails the new order assertion. Release42 includes0069 and
0070 and passed all fourteen Luma native package suites against platform91.
The first-profile dark preference belongs to packaged desktop defaults;
opening Settings does not overwrite a saved light selection.

`0080-settings-retain-live-display-apply-bar.patch` keeps the native display
transaction's Apply/Keep controls visible. The editor fold handler previously
hid this bar immediately because its display exemption covered only fixtures.
The live display adapter still owns temporary preview, persistent Keep, and
safe rollback. Regression tracking is in
`docs/operations/user-reported-regressions.md`.

`0090-lumaui-tv-opt-in-and-panel-set.patch` (TV Mode, docs/developer-platform/tv-mode.md):
Settings opts in to the TV home (`X-Luma-TV`, `X-Luma-TV-Tile=org.gnome.Settings-tv`,
`X-Luma-TV-Presentation=tv`; the wide tile is `tools/wide-tile.py` of the v4 Settings icon,
installed as `hicolor/scalable/apps/org.gnome.Settings-tv.svg`). In TV posture
(`luma_ui_tv_posture()`, followed live) the sidebar lists the TV set in the TV mockup's
order: Wi‑Fi, Bluetooth, Display, Sound, Appearance, Idle & Sleep, Apps, Remotes, a
separator, Accessibility, Account, About. Every other page stays and still opens by deep
link or search; nothing is removed outside TV posture. The drawn page names its parts for
LumaUI (`luma_ui_set_part`: header, back, hero, group, card, row), which only TV posture
draws differently (LumaUI's floating island); the page wash is not drawn on a TV. Joining
a secured network: the password field gets the TV keyboard's "Join" action
(`luma_ui_set_keyboard_action`) and Enter joins; a scan's redraw waits while the password
is being typed; the network owner reports the outcome (`joinDone`/`joinFailed`) and, in TV
posture only, a refused password stops the attempt (no shell prompt over the TV), reopens
the field with the password selected and says so in a toast, and a join says "Connected
to <name>". In TV posture a join saves the password in the NetworkManager connection
(psk-flags 0; system-wide where the session may modify system connections), never in a
user secret agent (the login keyring is locked under automatic sign-in and its prompt would
cover the TV); re-joining a saved network with a new password updates that profile
(autoconnect on) instead of adding another. OK on a saved secured network opens it in place
(Join with the saved password or a new one, Forget). Updates has no Settings page (About links to Depot), so the island leaves it out.
Requires luma-developer-platform with LumaUI API level 6.

`0091-lumaui-tv-pages.patch`: the TV-only pages and rows, each bound to the owner that
already keeps the value. Idle & Sleep (`tv-idle`): "Show the idle view after"
(Automatic / 5 / 10 / 20 minutes / Never) is shell-state `tv-idle-delay`, followed live by
LumaUI's `TvIdle`; "Turn the TV off after" (1 / 4 / 8 hours / Never) is
`org.gnome.desktop.session idle-delay`. Remotes (`tv-remotes`): the connected input device
from BlueZ as the hero (name, battery), "Pointer speed" (the mouse speed Mouse & Touchpad
shows, read 0–10) and "Pair a remote" into Bluetooth. Display gains Fit › Screen edges
(0–10 %, shell-state `tv-screen-edges`, applied live by gnome-shell 0326) in TV posture
only. Rows without an owner are hidden: Idle view (only Glance exists), Wake with the
remote, HDMI-CEC, Match the video's frame rate, HDR, Hold OK for options, Sound's Night
mode. Deep links `gnome-control-center tv-idle|tv-remotes` open the pages in any posture.

`0092-lumaui-tv-saved-network-actions.patch`: in TV posture, OK on a saved secured network
grows its row with its actions: Connect (with the saved password), Change password (the row
shows a password field, focused with the TV keyboard's Join; empty is refused) and Forget
(the destructive question, a TV sheet on Cancel). Outside TV posture nothing changes.

`0093-lumaui-tv-account-appearance-sound.patch`: TV posture only. Account opens `tv-account`,
the Luma account as Luma Connect keeps it (`org.projectluma.Connect1` GetState, followed by
StateChanged; adapter `tv-account`): signed in, the hero is the account's name and email with
Syncing and devices and Sign out opening Luma Connect; signed out or locked, Sign in opens Luma
Connect (`account_qr_hook` is where QR sign-in goes); no daemon, the hero says Connect is not
installed. Appearance names its accents and wallpapers as LumaUI chips (`chips`, `swatch`,
`chip`), lays the wallpapers out as 200-unit 16:9 chips 16 apart, and leaves out Light and Dark
(the TV is always dark; the mockup's page has none). Sound's hero is the output itself (icon,
name, volume) like every TV hero, with the outputs (when there is more than one) and Volume as
rows. Requires LumaUI API level 8 (page parts `chips`, `chip`, `swatch`).

`0094-lumaui-tv-about-board-facts.patch`: About on boards that hostnamed names no vendor for
(a Raspberry Pi, most Arm boards) shows the device tree's model line as Model, and an Arm
processor without a model name in /proc/cpuinfo is named from its core part number and count
("Cortex-A76 × 4"), so the page has the desktop's rows in the desktop's order. x86 and
anything that already reports both are unchanged.

`0095-lumaui-tv-wifi-nearby-in-place.patch`: a performance fix for every posture. Each Wi-Fi
scan report rebuilt the whole Wi-Fi page: every widget was destroyed and drawn again, the page
re-laid out, and the focused row (and, on a TV, the remote's place) lost, several times a
minute. The page now keeps a signature of everything it drew apart from the Nearby list; while
that holds, a report updates the list in place, keyed by network name: rows that show the same
thing are kept, changed rows are redrawn where they stand, new ones added, gone ones removed,
the order follows the scan and the header's count is updated. Anything else (Wi-Fi on/off, the
joined network, a join in progress or its outcome, a notice) still draws the page afresh, so
what is shown is unchanged. Test: `/settings/view/nearby-in-place` (kept rows are the same
widgets; the page reads exactly as one drawn afresh).


`0096-lumaui-tv-page-words-and-one-display-fixture.patch`: in TV posture, the pages the island
lists (Wi-Fi, Bluetooth, Display, Sound, Appearance, Apps, Accessibility, About) take the TV
mockup's title and one-line description in their header ("Display", "The picture on this TV.");
the page's live summary no longer replaces that line on a TV. Subpages and every other posture
keep their own words. Display: a fixture may describe its displays as the live reader does
(each with its logical rectangle), so a fixture can be one TV on HDMI; such a fixture is checked
and drawn by the live rules (any number of displays) instead of v70's built-in-plus-external pair.
The fixture About page reads its machine (`sys.model`, `sys.mem`, `sys.cpu`, `sys.gpu`, `sys.disk`)
from the fixture when it has them, else v70's ThinkPad. In TV posture a header without a top control
stacks its title and line as one with does (a wrapping line measured unconstrained made the head
taller than its words).

`0097-lumaui-one-image-decode-per-file.patch`: image and wallpaper pictures
share one running decode per file and size (pages rebuild on every owner
report, and each rebuild used to start another decode of the same image), and
a picture up to 1024 px of a file over 1 MiB decodes from the freedesktop
thumbnail, made once if missing. On a Raspberry Pi 5 five threads decoded the
6016x3384 wallpaper for a 240x135 card; Settings Wi-Fi key-to-frame p95
736 -> 300 ms.

`0098-lumaui-page-wash-300px-and-hidden-on-tv.patch`: the page wash was a
page-sized GtkDrawingArea, so every redraw rasterized and uploaded a cairo
surface of the whole page (on TV an empty one); it is now 300 px tall and
hidden on TV. Pi 5 4K Settings: cairo upload share 10% -> 1%, page-switch
key-to-frame p50 ~200 -> 169 ms.

`0100-lumaui-phone-search-keeps-bar.patch`: on a phone each keystroke in the
bar search re-emitted the list-first "showing" signal and rebuilt the action
bar around the focused entry from inside its "changed" handler. The stack now
moves only when its side changes and the bar is shown or hidden only when its
state differs (5 bar rebuilds for a 4-letter query before, 1 after, in a
LumaUI harness of the same wiring). `cc_luma_window_search` also runs the
search on a phone.

`0101-lumaui-mobile-network-with-a-modem.patch`: the LumaUI window listed no
route to the wwan panel. A live adapter watches ModemManager's objects on the
system bus without starting it and reports a modem the panel supports (the
capability test of `cc_wwan_panel_static_init_func`); Mobile Network is listed
after Wi-Fi only then, and the sidebar follows a modem coming or going. Before
the panel opens, the NMClient and MMManager it reads from the object storage
are created, as GNOME's window does at startup, so the `wwan` deep link works
too. Test: `luma-settings-live-modem` against a stand-in ModemManager.

`0102-lumaui-phone-panel-status-inset.patch`: on a phone the window bleeds
under the status bar and a LumaUI page sets its title island below it, but a
page still drawn by its GNOME panel (Mobile Network, Printers) put its header
bar in the status bar row. The panel host keeps the status inset
(`--lumaui-phone-frame-status`) on a phone, however the panel was opened.

`0103-wwan-mobile-data-on-by-default.patch`: with no NetworkManager profile
bound to the SIM, the Mobile Data switch said off while the FP6 cellular link
treats that state as on. The switch now reports on there. Turning data off
with no profile saves the carrier's first listed APN, bound to the SIM with
autoconnect off and marked as the switch's own
(`org.projectluma.mobile-data.switch-only`), which the link reads as off;
turning data on removes that profile so the link carries data again instead of
NetworkManager activating an APN the link did not choose. Profiles saved from
Access Point Names are unchanged. New APN profiles belong to the person
(`connection.permissions` user:<name>): a phone's session holds
`settings.modify.own` but not `settings.modify.system`. Roaming stays off.

`0104-lumaui-phone-requested-page-leaves-list.patch`: on a phone a page asked
for from outside was pushed over the list only when the page changed, so
`gnome-control-center wwan` after Back from Mobile Network left the list
showing. The command line and the launch-panel action now show the requested
page once the shell has opened it.

`0105-global-shortcuts-without-a-dialog.patch`: an application that asks for
a global shortcut through the GlobalShortcuts portal (Electron apps do at
launch) got GNOME's modal "Add Keyboard Shortcuts" window from
`gnome-control-center-global-shortcuts-provider`; closing it stored nothing,
so it returned on every launch. The provider now stores new shortcuts at once
and never shows the window. A new shortcut keeps the application's preferred
trigger only when it holds Super, or Ctrl and Alt together; anything else is
stored without a key. One notification from the application (FDO
`desktop-entry` hint) lists what was bound, the first time only. Shortcuts the
person already set are untouched, and the compositor still refuses a trigger
another shortcut owns.

`0106-lumaui-sound-volume-mixer.patch`: **Sound › Volume mixer**
(`sound-mixer`), the Settings side of the Shell's mixer (gnome-shell 0350):
the default output, System sounds and every app with a sound stream, each
with its volume, a live level, mute and (apps) the output it plays on. Apps
come from `org.projectluma.AudioDevices1` version 2 (`GetApplications`,
`ApplicationsChanged`, `SetApplication{Volume,Mute,Output}`, `GetOutputs`);
the output is the Sound page's own GVC controls (`vol`, and a new `mute` key
on the sound adapter). Outputs are named as the device rows name them, by
node name (`CFSINKS`: "Line Out", "Built-in Audio"). A wide page draws a
column per strip, the output's well first; a phone or a TV draws the same
strips as rows. The slider is LumaUI's scale and the level LumaUI's
`LumaAudioMeter`; a row lays the meter along its slider where the kit has
`luma_audio_meter_set_horizontal`. Levels are watched (`WatchLevels`) only
while the page is mapped in a window that is not suspended, and unwatched
on leaving; volume writes keep one call per app in flight. The row in Sound's
More group replaces Volume by app in live mode while the service runs at
version 2 (`mixer` flag); fixtures keep Volume by app.

`0107-lumaui-apps-openh264-switch.patch`: **Apps › OpenH264 video codec**,
the control Cisco's binary license asks for where the person manages it: a
switch with Cisco's attribution ("OpenH264 Video Codec provided by Cisco
Systems, Inc.") and a row that opens Cisco's terms
(`https://www.openh264.org/BINARY_LICENSE.txt`). The `h264` key is what
`luma-openh264 status` reports (`cc-luma-live-openh264.c`); a change runs
`pkexec /usr/bin/luma-openh264 enable|disable`, which luma-openh264's polkit
rule allows for the active local session, then reads the status again.
Without luma-openh264 the rows are left out; the Apps page does not wait for
the status.

`0108-lumaui-sound-volume-mixer-rows.patch`: **Sound › Volume mixer as
playing rows**, the Settings side of the Shell's Sound page. It replaces
0106's channel strips. The hero is the Sound page's: a tile for each output
of `org.projectluma.AudioDevices1` version 3 (`GetOutputs`: `label`,
`detail`, a glyph by `kind`), four to a line and wrapping (two on a phone),
the default one raised; a press makes another the default through the sound
adapter's `out` key (`CFSINKS` maps a node name to that key's id). Under
them the output's volume and its level in the slider's column, a
`LumaAudioMeter` without zones (32 segments 5 px tall, 3 px apart, 2 px
round). "Playing now" is a Settings group with a LumaUI `LumaMediaRow` for
each app the service marks `listed`: artwork and badge, the title, "App ·
artist" or "App · Paused at 14:02", the transport its player offers
(`ApplicationPlayPause`, `ApplicationNext`, `ApplicationPrevious`), volume
and mute, a press on the artwork (`RaiseApplication`), a 28-segment level,
and the output picker on the row's chip: LumaUI's menu, "Main output
(Speakers)" first, then every output (`SetApplicationOutput`); the chip is
raised while the app is sent elsewhere. "Other sounds" are Settings slider
rows, in the same kind of group, for the entries marked `other` (System
sounds, Phone). With
no listed app the card is left out and the header says "Nothing playing".
Up and Down move from one volume to the next. Levels are watched
(`WatchLevels`) for the listed apps and `output:` only while the page is
mapped in a window that is not suspended. Below version 3 the page shows
its unavailable state. Sound's row is always Volume mixer; the adapter's
`mixer` flag and its proxy go. `tests/fixtures/settings-v70.json` and
`settings-tv.json` list the page and carry `CFMIX` (the service's outputs,
applications and levels as JSON, with `icon_asset` and `art_asset` naming
the fixture's artwork): a fixture with it is drawn from it and asks nothing
of the bus; one without it asks whatever owns the service's name.

`0110-lumaui-apps-permissions-every-format.patch` (ADR-052 step 3): one page
per app for every format from `org.projectluma.AppPermissions1` (adapter
`appperm`, CFAPPPERM): Files (three levels, folders as chips), Devices,
Network and background, On screen (drawn by 0109 when it is in the build,
through a weak `cc_luma_view_on_screen_render`), Used recently, Remove with
the stray-document sheet; and Apps › Apps that can use all your files.
Without the service an app's page keeps its older rows. Release .79.

`0111-lumaui-luma-connect-sync.patch` (ADR-054; design-center 38858a5,
`mockups/connect-sync`): **Luma account › Sync** ("‹ Luma Connect"), read from
luma-connect-syncd (`org.projectluma.ConnectSync1`) by a new adapter, `sync`,
as CFSYNC (`GetState`, `ListApps`, `ListDevices`, again on `StateChanged` and
`AppsChanged`; an unchanged reading redraws nothing). The hero has the state tile, the state and its
line, the main switch and the storage bar ("1.8 GB of 5 GB", by kind beside
it, not on a phone); under it "Only your devices can read what syncs. Luma
can't." What syncs has a switch per ADR-054 category (`SetCategory`); App
data the four biggest apps with "size · state", "Uses Luma Connect" and
Delete synced data (`DeleteAppData`, polkit) for apps on the Sync API, and
"All N apps" (page `sync-apps`); Devices a class icon, "Class · synced …" and
Remove… with its confirm (`RemoveDevice`, polkit; a new recovery key comes
back when the removed device held it and is shown once); Recovery key's
Show… calls `RevealRecoveryKey` (polkit) and opens the key read-only.
Turning the switch on on the first device calls `BeginSetup` and shows the
key: 24 numbered words (4 columns, 3 on a phone), Save as a file… and
Print…, no Copy; Continue waits for "I've saved my recovery key somewhere
safe"; Cancel, Esc and the scrim call `CancelSetup` and leave Sync off; step 2
asks for three words, each green when it matches, and Turn on Sync
(`FinishSetup`, `SetEnabled`) waits for all three. On a device joining an
account that has Sync, it calls `RequestJoin` and shows the code in two wells
with the devices that can approve (`JoinChanged`, `GetJoin`), or the recovery
key field ("18 of 24 words", `JoinWithRecoveryKey`). Turning it off asks
first (`SetEnabled(false)`, polkit). The Shell's links open the page with
`('users', ['sync'])` and the join sheet with `('users', ['sync', 'join'])`.
A phone draws the sheet as a bottom drawer with stacked 44 px actions; a TV
at 1.5 times with the remote on Cancel. Fixtures carry CFSYNC
(`tests/fixtures/settings-connect-sync.json`) and may name `luma-v4-*`
artwork; `LUMA_SETTINGS_SYNC_SHEET=show|ticked|confirm|join|enter|key` shows
one sheet alone for conform. Test: luma-settings-connect-sync (words; a
stand-in luma-connect-syncd on a private bus: the tick gates Continue, Cancel
leaves Sync off, three words gate Turn on Sync, SetCategory). Needs
the platform with Prairie cloud-off, cloud-alert and laptop.

Re-review B3/S1/B2 (design-center f10cf9b): the joining device asks "Does
your other device show the same code?" with It doesn't match and Same code
(`ConfirmJoin`); Same code waits on "Choose Approve on your other device",
It doesn't match stops at "Stopped: the codes didn't match" with Change
password… and Start again. A `new_recovery_key` attention shows New
recovery key in the hero and "Replaced … · not saved yet" on the recovery
key row; Show new key… (`RevealRecoveryKey`, polkit) opens the new words,
and Done waits for "I've saved my new recovery key and thrown away the old
one" (`AcknowledgeRecoveryKey`). `join_requests_held` adds a line under
Devices. `('users', ['sync', 'newkey'])` opens the new key. Fixture:
`LUMA_SETTINGS_SYNC_SHEET=wait|tampered|newkey|newkey-ticked`,
`LUMA_SETTINGS_SYNC_STATE=newkey`, `LUMA_SETTINGS_SYNC_HELD=N`; needs
Prairie loader-circle.

Review 1 (design-center daccee5): the hero says Off / Waiting for approval
with the switch off; a removed device shows Removed from Sync with Sign in
again… (Luma Connect's sign-in, then the join sheet) and the rest of the page
dimmed to 45% and inert; Not approved has Use recovery key instead and Ask
again (`RequestJoin`); the read-only key has its own words and Done; Show
versions opens Sync › {App} (page `sync-versions`, `('users', ['sync',
'versions', APP])`) with the copies `ListConflicts` keeps and Use this one…
(`UseVersion`, after a confirm); `('users', ['sync', 'remove', DEVICE])` opens
that device's Remove confirm (the recovery-key banner's Remove…). Words and
codes go only to a `luma-connect-syncd.service` owner of the bus name (wire
format 2).

`0112-lumaui-settings-list-first-at-phone-width.patch`: the window chose its
layout once, from the device identity, so a computer's window at phone width
(a phone shell, a narrow tile, a 400 px VM) kept the two panes, and their
minimum width held it wider than the screen. On a computer the window now has
a breakpoint under the phone tier (560 px, or the two panes' own minimum width
where that is wider): under it the sidebar and the island move into a
`LumaListFirst` (list, push, Back); wider, `set_frame` lays out the two panes
as before. Narrowing shows the page the window was on; a window opened narrow
shows the list unless a page was asked for. A TV keeps its frame.
`test-luma-window` covers open narrow, push/Back, widen, narrow again and a
1180 px open.

`0114-lumaui-settings-reopens-its-page.patch`: Settings adopts LumaRestore
(ADR-055). Its LumaUI window has the restore key `settings` and saves the page
it shows; restored or continued, the window opens on that page.

`0116-lumaui-app-page-windows-group.patch` (on 0110): the app page's Windows
group after On screen, "Reopen with your windows". Off adds the app's desktop
ID to `org.projectluma.session excluded-apps` (restore after restart and
Continue); an app with `X-Luma-Continue=false` (read from a Flatpak's deployed
entry too) shows the row off and disabled. Fixture keys on the app's entry:
`reopen`, `reopen_self`.

`0109-lumaui-apps-display-over-other-apps.patch`: what apps may draw outside
their windows (layer-shell surfaces; Mutter 0043–0045, gnome-shell 0393),
read from the Shell's `org.projectluma.LayerShell1` (`Apps`, `Surfaces`,
`OverlayApps`) by a new adapter, `layer`, as `CFLAYER`. An app's page gets an
**On screen** group above Allowed to: Display over other apps, Add a panel,
Desktop background and Take the keyboard, each with its usage ("Used today",
"Never used"); usage and tile are violet (LumaUI token `overlay`) only while
the capability is in use. **Apps › Display over other apps** lists the apps
allowed to draw overlays and those that asked and were refused; apps that
never asked are not listed; `launch-panel` `('applications', ['overlay-apps'])`
and `gnome-control-center applications overlay-apps` open it. Every switch calls `SetCapability`, which stores
the choice (permission store table `luma`, entry `display-over-apps`) and
applies it at once. Desktop background replaces Change wallpaper and Take the
keyboard replaces Keyboard shortcuts: the one switch also writes the portal's
`wallpaper` entry (sandboxed apps) and GNOME Shell's `shortcuts-inhibitor`
entry, and shows on when either allows it. Without the interface nothing is
drawn and the old rows stay. The `layers-2` and `panel-top` glyphs are
Prairie's (platform 1.luma.154). Test:
`luma-settings-layer-shell`; conform: `settings-overlay-perms`.

`0113-lumaui-windows-reopen-after-restart.patch`: Windows & Workspaces gets a
Windows group with "Reopen windows after restart" (Lucide `rotate-ccw`),
bound to `org.projectluma.session` `reopen-windows`, the shell's session
restore (ADR-055, gnome-shell 0392). Without that schema the group is left
out. Control center .78.

`0115-lumaui-sync-continue-group.patch` (on 0111): Luma Connect › Sync gets the
device-local Continue group between What syncs and App data: "Offer windows
from my other devices" (`continue-offer`), "Let my other devices continue from
this <device>" (`continue-share`; off withdraws this device's record through
`ConnectSync1.PublishContinue`), Saved windows with Clear
(`ConnectSync1.ClearContinue`, no confirm), and the TV note. Fixture state is
`CFSYNC.continue {offer, share, windows, saved}`.


`0117-lumaui-sync-clipboard-row.patch`: Settings › Luma account › Sync lists
Clipboard (ADR-062) after Keyboard, on by default (`SetCategory clipboard`).

`0118-lumaui-live-unlisted-wallpaper.patch`: live Appearance accepts a
picture that is none of GNOME's listed wallpapers (Connect Sync's files, the
handheld `luma-prism.png` default). The appearance adapter publishes the file
`picture-uri` names as the `current-wallpaper` asset; Appearance, Windows,
Shelf and Notifications draw it, no tile is current, and accent and wallpaper
picks still write. Before, the preview asked the fixture loader for an empty
asset ("Unknown fixture asset…") and every pick failed validation ("Choose a
value within the available range"). Tests: `live-unlisted-wallpaper`,
`live-handheld-wallpaper` (phone and tablet posture on `luma-prism.png`).

`0119-lumaui-dock-follows-your-devices.patch`: Dash and Home Screen end with a
"Your devices" group holding one switch, "Use the same dock as your other
computers" (the words come from `ConnectSync1.GetDock`: computers, phones,
tablets or TVs), bound through the live adapter `docksync`
(`cc-luma-live-dock-sync.c`, keys `dockSync`, `dockSyncText`, `dockSyncWith`,
`dockSyncAsk`, `dockSyncKeep`) to `SetDock`. Turning it back on while the docks
differ (`Error.DockChoice`) asks in place: Keep this one or Use theirs. Without
Connect Sync the group is left out; fixtures carry no dock keys.

`0120-lumaui-sync-hop-group.patch`: Settings › Luma account › Sync gets a Hop
group after Continue on member devices (docs/hop/security.md): "Allow my
devices to Hop in" (`org.projectluma.HopAuth1.SetEnabled` on the system bus;
polkit asks for the administrator's password to turn it on, not to turn it
off), "Ask before letting my devices in" (`SetAskOwnDevices`, off by default:
the account's own devices come in on the password alone, security.md A-1; on,
someone using the computer allows or denies each one; turning it off needs the
administrator's password), "Paused after many wrong passwords" with Resume, and
one row per device viewing now with its route and Stop. Without luma-hop-auth
the switch shows off. Fixtures: `CFSYNC.hop {enabled, ask, paused, sessions:
[{id, name, route}]}`.

`0207-settings-say-no-to-windows-elsewhere.patch`: the Hop group says that
windows can go to the account's other computers (docs/borrow/README.md) and
takes a no. It reads `~/.config/luma-borrow/off`, so the page never starts
`luma-borrowd`, and changes it with `org.projectluma.Borrow1.SetAllowed`. No row
without the luma-borrow package; fixtures: `CFSYNC.hop.windows`.

`0121-lumaui-displays-beam-page.patch`: Settings › Displays › Beam (ADR-060),
the page `display-beam` (`cc-luma-view-beam.c`) and the live adapter `beam`
(`cc-luma-live-beam.c`: keys `beamOwned`, `beamOn`, `beamReach`, `beamRoom`,
`beamCode`, `beamCodeText`, `beamName`, `beamSilence`, actions `beamNewCode`,
`beamPin`, `beamForget`; data `CFBEAM.screens`) on luma-nearbyd's
`org.projectluma.Beam1` and `Beam1.Receiver`. Displays shows a Beam row while
Beam1 is on the bus and a Cast row (the 0016 page) otherwise; `display beam`
and `display cast` follow the same rule. Conform: `settings-beam`.
Since `0195` the open page looks for screens (key `beamLook`, StartDiscovery) and asks each what
it can do (ProbeScreen); `beamLeft` and `beamSaved` come from `org.projectluma.Nearby1`, `beamHere` (who beams
here, with a button that stops it) from the running sessions. Room mode
doesn't admit anyone in luma-nearbyd, so its row is only on a TV, or where it's already on.

`0122-lumaui-nearby-page.patch`: Settings › Nearby (ADR-059), pages `nearby`
and `nearby-blocked` (`cc-luma-view-nearby.c`), listed after Bluetooth while
`org.projectluma.Nearby1` answers; live adapter `nearby`
(`cc-luma-live-nearby.c`: `nearbyReach`, `nearbyLeft`, `nearbyAsk`,
`nearbyDevice`, `nearbyCode`, actions `nearbyForget`, `nearbyUnblock`,
`nearbyShowCode`; data `CFNEARBY.saved/blocked` from `GetTrusted`). Save folder
and bridges are `org.projectluma.nearby` `save-folder` (s), `bridges` (b) and
`experimental-bridges` (b); their rows stay hidden until a package ships that
schema. Conform: `settings-nearby`.
Since `0192` the page is about `org.projectluma.Nearby1.Hand` (luma-nearby-hand, which
receives the files, as Quick Options is); of luma-nearbyd it uses only what Beam needs.
Since `0193` the choice is made at Nearby1.Hand alone, which passes it on to Beam and says
whether Beam is still open to more (`BeamOpen`). `%check` runs the page against the real
service with three made-up devices that try to send, and holds its words, and Quick
Options', to `src/luma-nearby-hand/data/who-can-send.json` (`tests/who_can_send.py` there).

`0123-lumaui-panel-deeper-stays.patch`: a page shown as its GNOME panel while
its owners report still becomes the LumaUI page (`model_changed`), except when
the panel was opened with parameters (`gnome-control-center system datetime`)
or shows a subpage past the one Settings opened it on (pushed by the panel or
the person). Test: `/settings/window/panel-deeper-stays`.

`0124-lumaui-bluetooth-click-during-report.patch`: an owner report bumps the
view generation at once while the Bluetooth page batches its redraw (100 ms)
and re-binds retained rows only when rendering, so a click in between was
dropped. A click on a stale Bluetooth command with a refresh pending renders
first; a retained, unchanged row then acts, a changed or detached row stays
inert. Test: `luma-settings-live-bluetooth` (the test now waits on owner
readback and leaves run-queue wait out of its main-loop gap checks).

`0125-lumaui-appearance-measure-without-width.patch`: asked for a height with
no width, the phone Light/Dark previews and the wallpaper grid answered with
their natural-width height as the minimum, above what a phone-width column
asks, so every fresh render of Appearance at phone width logged GTK
min-over-natural layout warnings. They now answer the height at the minimum
width as the minimum. Test: `/settings/view/live-handheld-wallpaper` (a pick
redraws Appearance at phone width with warnings fatal).

`0126-about-arm-processor-name.patch`: Arm cores without a model name in
`/proc/cpuinfo` (Qualcomm Oryon, most Arm boards) left About's processor blank.
`get_cpu_info` now falls back to the SoC's name with the CPU count
(`panels/system/about/cc-luma-processor.c`): a Qualcomm socinfo id table
(`/sys/devices/soc0/soc_id`) for products sharing one die, then the device
tree root's compatible list, socinfo's part name, the compatible's vendor and
part, and last the Arm core (MIDR implementer 0x41). x86 keeps upstream's
model name. The Cortex fallback 0094 added to `cc-luma-live-system.c` moves
here, so the desktop About page, System Details and the LumaUI page read one
name. Test: `luma-settings-processor` (fixtures: Zenbook A16, X Elite and X
Plus, Raspberry Pi 5, Pixel 9, Pixel 5a, Fairphone 6, Titan 2 Elite, RK3588,
ACPI Arm, x86).

`0127-luma-background-activity-first-party-always-allowed.patch`: on
Background Activity, an agent luma-background marks `system` (Luma's own
app: always allowed, `SetAllowed` cannot turn it off) shows a dim "Always
Allowed" label in place of its switch, and its subtitle drops "Always On".
Agents without the key keep the switch.

`0128-settings-bluetooth-own-bluez-client.patch`: the native Bluetooth page
registers its pairing agent, pairs, cancels and discovers on a system bus
connection of its own. Settings builds GNOME's Bluetooth panel first and keeps
it, and its BluetoothSettingsWidget holds the shared connection's agent and
discovery session; BlueZ allows one of each per sender, so the page's
RegisterAgent failed with AlreadyExists and its StartDiscovery with
InProgress. A discovery start refused as InProgress or NotReady is not
reported, and the page keeps renewing its discovery lease until the adapter
is powered (also after power returns from Quick Options). Test:
`luma-settings-live-bluetooth` (its BlueZ keeps one agent and one discovery
per sender; GNOME's panel holds both on the shared connection).

`0129-settings-screen-lock-double-tap-to-wake.patch`: Screen lock gets a
**Double-tap to wake** switch under "Turn the screen off after", bound to
Mutter's `org.projectluma.peripherals.touchscreen` `double-tap-to-wake`
(mutter 0060). The Settings window's page reads and writes it through the
Privacy adapter's GSettings table (a table of its own, so the page is ready
without it); the GNOME Privacy panel's native page through a fourth
CcLumaPreferences observer (writability, recovery record, async write,
redraw on change). The row is there only where the key is installed and a
touchscreen, or a pen digitizer libwacom describes as built into a display or
the computer, is attached: the inputs Mutter's input mapper ties to a screen.
Devices come from GsdDeviceManager (udev), so the row comes and goes with
hotplug. Tests: `luma-settings-live-you` (write and readback on a test copy
of the schema) and `test-luma-view -p /settings/view/double-tap-to-wake`
(both pages; no row without the key, without a touchscreen, or with a
separate drawing tablet).

`0130-settings-power-button-hold-for-menu.patch`: the Power button row
(`power-button-action`) chooses what a short press does and its subtitle says
that holding the button opens the power menu, which GNOME Shell now owns
(gnome-shell 0435). Sleep stays the default. Test: `test-luma-live-gsettings`
writes Nothing and Sleep and reads Sleep back.

`0131-lumaui-bluetooth-discovery-only-while-shown.patch`: the Bluetooth page
renewed its discovery lease for as long as the page was open, so Settings
left in the background (a phone after pairing) kept BlueZ inquiring every
few seconds. Inquiry shares the radio with connected devices and starved
A2DP on a Pixel 8 Pro into stop/start audio with WirePlumber "Missing
completion reports" (smooth again with discovery stopped). The page now
renews only while its window is mapped and neither minimized nor suspended
by the compositor, gives the lease up at once when it is hidden, and starts
again when it is shown. Leaving the page or closing Settings also gives the
lease up immediately instead of after the 30 s lapse.

`0132-lumaui-reopen-apps-choice.patch`: under "Reopen windows after restart"
(0113), while it is on, three choices bound to `org.projectluma.session`
`reopen-apps` (Shell 0438, key `reopenApps`): All apps, Luma and Linux apps
(Android apps don't reopen) or Android apps. A Shell without the key shows no
choice.

`0133-lumaui-phone-scroll-hint-fade.patch`: on a phone a Settings page with
more below its last visible row gave no sign that it scrolled, because
overlay scroll bars are hidden at rest. A Bluetooth headset listed below the
first few nearby devices was never seen. While the page can scroll down, its
foot now fades darker (GTK's own `undershoot` indicator, styled in
`luma-settings.css`); the fade goes at the end of the page. Phone width only.
`0134-lumaui-users-fingerprint-enrollment.patch`: the live Users page grows a
Fingerprint row under Password. The live users adapter owns one
CcFingerprintManager and publishes its state as `me.fp`; the row stays hidden
without a reader and shows On/Off otherwise, and Set up…/Manage…
presents the stock enrollment dialog (CcFingerprintDialog) through the
`luma-settings-native.fingerprint` action, the same pattern Password uses for
CcPasswordDialog. The dialog refreshes the manager after every enrollment or
removal, so the row follows along. The dialog blends with LumaUI: its buttons
carry the Luma text-button classes and the Users stylesheet dresses the sheet
surface (dialog.cf-fp-sheet) with the Settings sheet vocabulary (cs-sheet):
opaque sheet token, hairline, soft shadow, 22 px radius and cs-h2 title
metrics, in both bottom-drawer and floating presentations. The fixture page
keeps its mockup switch.
`0135-lumaui-keyboard-layout-search.patch`: Keyboard › Add a layout lists
every layout the system offers, now sorted, with a search field
(`luma_floating_menu_set_search`, LumaUI API level 22): typing narrows the
rows, Enter adds the first match. The shared picker (`cc_luma_view_picker`)
shows the field for any list of 15 choices or more (languages, formats,
time zones, display modes). Menus stay inside the window and scroll
(luma-developer-platform).
`0136-dash-auto-hide-and-maximized-fill.patch`: the Dash page gains a
Behaviour switch for shell-state `shelf-auto-hide` (`autoHide`, left out on a
phone), and Desktop border on the Windows page gains "Maximized windows fill
the screen" (`maxFill` <-> `maximized-fill-screen`) under Border size,
insensitive while the border is off. Rows are left out without the key.
`0140-lumaui-vibration-on-sound.patch`: Sound gains a Vibration switch, a
Strength slider and "Vibrate when typing" where udev lists an input device
with FEEDBACKD_TYPE=vibra, the property feedbackd itself opens its motor by.
Other computers have no such rows. They write feedbackd's
`max-haptic-strength` (0 is off; `org.gnome.Settings vibration-strength` keeps
the strength to return to) and `org.gnome.shell.keyboard haptics`. The slider
plays one buzz (`org.sigxcpu.Feedback.Haptic.Vibrate`) when it is let go.

`0143-settings-battery-level-unknown.patch`: UPower's 0% for a level the kernel
can't read is shown as unknown, and left out of the sidebar.

`0196-settings-one-navigation-plain-toasts.patch`: a search draws every page
into its results. "Folders to search" bound the live folder index to the
window's one view as it was drawn, and the view then refused every other page
until the window closed, in a toast for developers. The index now belongs to
that page while it is shown, and `CcLumaShell` is the one owner of navigation:
rows, the sidebar and the command line all ask it, the last request is what is
shown, and it ends a search with its field. A page neither LumaUI nor a GNOME
panel can show says so itself, with Try again. An error becomes a toast only
through `cc-luma-said.c`: Settings' own sentences listed there, else the
page's; everything else goes to the journal, as do errors found while drawing
and answers for a page the person has left.

`0197-settings-search-leaves-the-apps-list-whole.patch`: from 40 apps on, Apps
recycles its rows, and a search moved rows it found out of that list, which
kept using them after they were freed (a crash, or gaps in Apps). In a search
the page has plain rows for the apps that match, so apps the list had no row
for yet are found too.

`0199-settings-new-recovery-key-counts-once-saved.patch`: Replace… and removing
a device that knew the recovery key show new words first; Done makes them the
key (`AcknowledgeRecoveryKey`), Later leaves the old one. Goes with the
luma-connect-sync that keeps the recovery key until then.

`0201-settings-sync-switches-for-networks-and-passwords.patch`: switches for
Wi-Fi networks and app passwords on the Sync page (`SetCategory`), and a row to
the Dash page, which has the Dash's own switch and its question.

`0200-settings-sync-says-what-luma-can-read.patch`: the Sync page's "only your
devices can read" speaks of Connect Sync; a second line names what Luma's apps
send to the Hub without end-to-end encryption. Drop a kind from that line in
the change that encrypts it.

`0202-settings-joining-is-in-only-once-it-is.patch`: a device approved on
another one is not "Up to date" before the code was compared here (GetState's
`member` false, `join` "compare"); turning Sync on brings the same code back. A
request nobody answered says so. The signed-out page has Sign In…. The join
sheet was read after closing had freed it.

`0205-settings-remove-a-lost-device.patch`: Remove… on the Sync page has "It's
lost or stolen": the old recovery words end at once (`RemoveDevice`'s second
argument), the new ones are shown and count already.

`0206-settings-view-tests-run-to-their-end.patch`: test-luma-view ended at its
Bluetooth page, so nothing after it was tested. The test waits for the page's
100 ms, for the lock screen's record to reach the disk, and knows Dark before
Light. In the sample data a device being paired says so again.

`0208-settings-my-devices.patch`: Sync › My devices, for luma-device-files
(`org.projectluma.Files1`): the switch, one for every drive, the devices that
were let in with Remove Access and Take Back All, and how much room earlier
versions take with Clear. Without the service there is no row and no page.

`0209-lumaui-esim-page.patch`: Settings › eSIM lists the plans on the phone's
eSIM (`org.projectluma.ESim1`, src/luma-esim-broker), one row each: carrier,
name and last digits, with a switch. ⋯ on a row grows the action bar into the
plan's name and Delete, which always asks with the plan's name; Add plan, the
page's action, grows into scanning, a picture or the code. The list is read
again on opening the page, on the service's signal and, after a failure, by
itself for two minutes. The sidebar row needs the model key `esimPresent`, set
once a chip has answered; the service is only asked while ModemManager reports
a modem. The QR scanner (camera portal, zbar) and the locked activation code
live in Settings, their only user. A confirmation code goes to the service as the
pipe’s second line. `CodeRefused`, `ConfirmationCodeRequired`, `ServerUnreachable`
and the other error names each have a sentence; the service’s own text is never
shown.
