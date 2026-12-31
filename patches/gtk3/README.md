# GTK 3 downstream patches

Project Luma retains GTK's upstream name, SONAME, ABI, APIs, metadata, and
license. This narrow Fedora-derived downstream gives ordinary GTK 3 windows
the LumaUI window (`src/luma-platform/appkit/lumaui-toolkit.css`, "The LumaUI
window, v70") at the toolkit boundary. The installed Luma GTK 3 theme
(`src/luma-shell-state`: `gtk.css`/`gtk-dark.css` generated from
`config/shared/design-tokens.json`, `luma-common.css`, `gtk3-assets/`) owns the
presentation: the 20px frame with the v70 shadow, the 46px title row, the
identity metrics, the three separate 30px window controls with Lucide glyphs
and the application's own flat 30px title-row buttons. No per-user stylesheet,
launch wrapper, extension, or runtime mutation is used.

- `0000-luma-fedora-spec.patch` gives the package a deterministic Luma release
  and registers the maintained source patches.
- `0001-luma-generic-application-identity.patch` gives each ordinary
  application-owned window's title bar one identity: the icon (22px tile),
  name and chevron of the application's desktop entry, ahead of the
  application's own title-row widgets, opening the application's menu
  (`GMenuModel`/`GAction` state, never duplicated). The entry is the one named
  after the application ID, else one whose `StartupWMClass`, desktop ID or
  `Exec` names the application ID or the program (an interpreter never counts).
  No entry, no identity: the title row never shows a program name, a raw
  application ID or the window title in its place. A title that only repeats
  the identity is not shown again. Transient windows, explicit AppKit
  identities and `luma-no-automatic-identity` are untouched. The application's
  header-bar widgets stay in the title row.
- `0002-luma-native-application-surfaces.patch` marks `GtkApplicationWindow`
  and its child (`luma-native-window`, `luma-native-work-surface`) so the theme
  sets the content on an island; `luma-no-native-surfaces` opts out.
- `0003-luma-paned-islands.patch` marks a `GtkPaned` on the work surface as a
  split so the theme presents its panes as sibling islands.
- `0004-luma-window-gutter.patch` folds a legacy container border width on
  `GtkApplicationWindow` into the Luma gutter unless the window opts out with
  `luma-no-native-surfaces`.
- `0005-luma-frame-child-clipping.patch` adds the opt-in `luma-clip-children`
  `GtkFrame` contract: the frame clips its child to its CSS rounded box (the
  identity's icon tile, Quick View). Unmarked frames are unchanged.
- `0006-luma-window-frame-corners.patch`: a maximized client-side window keeps
  the shadow the theme gives `.maximized decoration` (only the shadow's
  extents, inside the work area); a theme without one keeps the edge-to-edge
  window. The window background and children are clipped to the decoration's
  rounded box, so all four corners keep the frame's radius.
- `0007-luma-wayland-viewport-touch.patch` keeps touch scrolling steady on
  Wayland, vertical and horizontal. GDK translates all pending touches to the
  content's window at once; scrolling for the first moves that window, so the
  next ones read as a finger moving back. `GtkScrolledWindow`'s gestures take
  the position from the root coordinates and the window's current origin
  instead. X11, the mouse and gestures on other widgets are unchanged.

Flatpak applications run their runtime's stock GTK 3, which reaches the same
theme files through the `org.gtk.Gtk3theme.Luma` and
`org.gtk.Gtk3theme.Luma-dark` extensions (branch 3.22, laid out by
`scripts/depot/runtime/gtk3-theme-extension.sh` and exported by
`scripts/depot/publish-runtime.sh`; both are in the offline app baseline): the
CSS applies there, the C contracts above (identity, islands, maximized frame)
do not.

Upstream: <https://gitlab.gnome.org/GNOME/gtk/>
