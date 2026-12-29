# GTK 4 downstream patches

Project Luma retains GTK's name, SONAME, APIs, ABI, metadata, license, and
upstream identity. These patches are a narrow Fedora-derived downstream used to
own distro-wide window material at its canonical toolkit source.

- `0000-luma-fedora-spec.patch` gives the Fedora 44 package a deterministic
  Luma release and registers the source patch.
- `0001-luma-calm-window-shadow.patch` changes only ordinary light-mode CSD
  active/backdrop shadows as the narrow first downstream step.
- `0002-luma-native-window-elevation.patch` draws the LumaUI window frame
  (lumaui-toolkit.css, v70 .win) on ordinary GTK CSD windows: the window
  material (`lumaui.colors` window_top / window_bottom, which the title row
  shows), 20px corners, the --sh-win stack and the top rim in Light and
  Dark, the same elevation
  when inactive, and the frame kept by maximized and tiled windows in the
  inset work area. Full screen has no frame; popups, message dialogs and
  server-side decoration keep their own rules.
- `0003-luma-native-headerbar-chrome.patch` makes the LumaUI title row the
  GTK default: 46px on the window's own material with no band, the start
  edge 14px and the end edge 10px in, Figtree, and an inactive window drawn
  at rest. Window controls are three separate 30px squares 2px apart with
  the Lucide minus, maximize-2 and x glyphs (`lumaui-*-symbolic` from the
  icon theme, GTK's names otherwise), hover fill, red Close and a keyboard
  focus ring.
- `0004-luma-generic-application-identity.patch` derives one compatibility
  identity per application-owned `GtkWindow` from the real GtkApplication
  metadata, GMenuModel, and GActions, including registered windows that do not
  use the narrower `GtkApplicationWindow` subclass. Explicit AppKit identities
  and the documented escape class remain authoritative. It observes late
  `GtkWindow:application` assignment so builder-created header bars follow the
  same toolkit contract.
- `0005-luma-application-identity-presentation.patch` gives that identity
  LumaUI's geometry (22px icon tile with a 6px radius, Figtree 13.5px/600
  name, 14px chevron, 9px apart, no plate) in maintained SCSS and generated
  release CSS.
- `0006-luma-native-application-surfaces.patch` marks ordinary
  `GtkApplicationWindow` content as the shared Luma work surface.
- `0007-luma-generic-application-frame.patch` completes the generic frame:
  identity resolution through `GDesktopAppInfo` (the application ID's
  entry, then an entry whose StartupWMClass, desktop ID or Exec names the
  application ID or the program; interpreters never count), no identity when
  nothing resolves (never a program name, raw ID or window title), ordered
  icon fallbacks and a clipped 6px icon tile, suppression of a synthesized
  title that repeats the identity, the generic command row hosted by the
  window's `GtkHeaderBar` (real widgets re-hosted below the 46px title row,
  `pack`/`remove` routed, `luma-no-command-row` opt-out), and the work
  surface's rounded clip and 9px rhythm, in both the maintained SCSS and the
  generated release CSS.
- `0008-luma-title-slot-and-paned-islands.patch` hosts non-text title widgets
  on the command row and presents a `GtkPaned` work surface as two clipped
  islands separated by the 9px handle.
- `0009-luma-split-island-shadows.patch` keeps a pane island's deep shadow off
  the neighbouring pane (negative spread of at least half the blur), in the
  SCSS and the generated release CSS.
- `0013-gsk-restore-the-clip-when-a-first-node-is-rejected.patch` is an upstream
  GSK bug fix, not a Luma change: when a clip node is rejected as a render
  pass's first node, the GPU node processor restored the scissor but copied the
  narrowed clip back over the saved one, so later nodes in the pass were
  clipped away and GSK warned that clipping is broken. Prepared for upstream
  submission; drop it once GTK carries the fix.
- `0014-gsk-cover-hinted-glyph-outlines.patch` is an upstream GSK bug fix, not
  a Luma change: text node bounds and the GPU glyph cache used unhinted glyph
  extents while hinted fonts draw edges moved onto the pixel grid, so the
  hinted rows above them (the top bar of a 7, the dot of an i, the hook of an
  f, accents) were left out of redraw regions and atlas boxes and went missing
  from typed text. Both now also cover the grid-fitted extents. Present in
  4.22.4 and on main (regression of #6568/#6577); prepared for upstream
  submission; drop it once GTK carries the fix.
- `0017-luma-maximized-shadow-extents.patch` allocates the actual CSS outer
  shadow for maximized CSD windows in Luma's inset work area. Maximized styles
  with no outer shadow still have zero margins; fullscreen remains zero and
  only floating windows receive resize-handle minimums. The frame rectangle,
  work-area padding, restore state and unrelated client layout are unchanged.
  `tests/toolkit-native/maximized-shadow.py` exercises the native library's
  state transitions through the standard X11 WM interface; compositor visual
  evidence is a separate gate.
- `0018-luma-stock-edge-states-off-luma.patch` keeps the frame in maximized
  and tiled states only where the compositor advertises
  `luma_window_shape_manager_v1` (Luma's mutter, whose inset work area leaves
  room for it). On any other Wayland compositor a maximized window has no
  shadow extents and a display sheet at `GTK_STYLE_PROVIDER_PRIORITY_USER - 1`
  restores GTK's stock edge rules (square corners, no outer shadow) over the
  libadwaita and LumaUI sheets; a tiling compositor that places the surface
  at the tile without the geometry offset (Hyprland) then fills the tile.
  X11 and the other backends are unchanged. `tests/toolkit-native/edge-window-states.py`
  maximizes a window under a headless weston, which has no such global.
- `0019-luma-vulkan-drivers-of-this-machine.patch` loads only the Vulkan
  drivers the machine's GPUs can use. The loader opens every installed one (12
  in Mesa's x86_64 package, two of them with LLVM) at each start of each
  application. The kernel driver behind each `/dev/dri/renderD*` says which
  ones to keep (`VK_LOADER_DRIVERS_SELECT`, set around the two calls that read
  it); every GPU present counts, and it is read at each start, so second and
  plugged-in GPUs are found. An unknown driver, a virtual GPU, NVIDIA without a
  render node, WSL or a choice already in the environment loads all, as does
  a driver that is missing. Without a GPU, GTK's order initialized lavapipe,
  then llvmpipe, and drew with lavapipe; it now draws with llvmpipe alone.
  `tests/toolkit-native/gpu-drivers.c` checks made-up machines.
- `0020-gsk-blur-at-the-size-it-is-drawn.patch` blurs at the size a node is
  drawn at, where cairo draws it. GTK turns SVG icon files into pictures with
  cairo and blurred in the drawing's own pixels, so each filter of a 22 px
  application icon cost a megapixel. GTK's main branch has this; drop the
  patch with 4.24. `tests/toolkit-native/small-blur.py` checks picture and cost.
