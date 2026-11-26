ui_headers = files(
  'luma-reorder-hint.h',
  'luma-welcome-view.h',
  'luma-empty-state.h',
  'luma-application-icon.h',
  'luma-action-bar.h',
  'luma-adaptive-scaffold.h',
  'luma-application-window.h',
  'luma-pane.h',
  'luma-media-fader.h',
  'luma-audio-meter.h',
  'luma-volume-slider.h',
  'luma-mixer-strip.h',
  'luma-media-row.h',
  'luma-segmented-control.h',
  'luma-inspector-section.h',
  'luma-histogram.h',
  'luma-curve-editor.h',
  'luma-color-well.h',
  'luma-context.h',
  'luma-surface-backdrop.h',
  'luma-window-shape.h',
  'luma-window-capture.h',
  'luma-restore.h',
  'luma-save-sheet.h',
  'luma-ui.h',
)

# LumaUI parts (ADR-052). A part's header joins the introspected sources with
# its implementation, in ui_part_sources.
ui_part_headers = files(
  'luma-ui-kit.h',
  'luma-layer-host.h',
  'luma-mode-switch.h',
  'luma-corner-pill.h',
  'luma-sidebar-foot.h',
  'luma-sidebar-toggle.h',
  'luma-badges.h',
  'luma-toast.h',
  'luma-destructive-dialog.h',
  'luma-stacked-button.h',
  'luma-controls.h',
  'luma-choice-list.h',
  'luma-progress-line.h',
  'luma-details-pane.h',
  'luma-table-header.h',
  'luma-action-center.h',
  'luma-cards.h',
  'luma-file-card.h',
  'luma-selection-bubble.h',
  'luma-navigation-trail-bar.h',
  'luma-menu-drawer.h',
  'luma-contact.h',
  'luma-text-field.h',
  'luma-place-search.h',
  'luma-message-bubble.h',
  'luma-type-label.h',
  'luma-island.h',
  'luma-title-island.h',
  'luma-list-first.h',
  'luma-tab-bar.h',
  'luma-navigation-sidebar.h',
  'luma-media-transport-lcd.h',
  'luma-creative-workspace.h',
  'luma-creative-tools.h',
  'luma-creative-layers.h',
  'luma-creative-properties.h',
  'luma-arrange-view.h',
  'luma-color-picker.h',
  'luma-timeline.h',
)

ui_c_args = []
# GDesktopAppInfo is freedesktop-only (not on macOS, Windows or Android).
if gio_unix_dep.found() and meson.get_compiler('c').has_header('gio/gdesktopappinfo.h', dependencies: gio_unix_dep)
  ui_c_args += '-DLUMA_HAVE_DESKTOP_APP_INFO'
endif
if gtk_x11_dep.found() and x11_dep.found()
  ui_c_args += '-DLUMA_HAVE_X11'
endif
wayland_protocol_sources = []
if wayland_client_dep.found()
  ui_c_args += '-DLUMA_HAVE_WAYLAND'
  wayland_scanner = find_program('wayland-scanner')
  # ext-background-effect-v1 (standard), luma-window-shape-v1 and
  # luma-window-capture-v1 (Luma's Mutter; the same XML is the Mutter
  # package's protocol source).
  foreach protocol : ['ext-background-effect-v1', 'luma-window-shape-v1',
                      'luma-window-capture-v1']
    protocol_xml = files('../protocols/' + protocol + '.xml')
    wayland_protocol_sources += custom_target(
      protocol + '-client-header',
      input: protocol_xml,
      output: protocol + '-client-protocol.h',
      command: [wayland_scanner, 'client-header', '@INPUT@', '@OUTPUT@'],
    )
    wayland_protocol_sources += custom_target(
      protocol + '-client-code',
      input: protocol_xml,
      output: protocol + '-client-protocol.c',
      command: [wayland_scanner, 'private-code', '@INPUT@', '@OUTPUT@'],
    )
  endforeach
endif

ui_sources = files(
  'luma-reorder-hint.c',
  'luma-welcome-view.c',
  'luma-empty-state.c',
  'luma-application-icon.c',
  'luma-action-bar.c',
  'luma-adaptive-scaffold.c',
  'luma-application-window.c',
  'luma-tv-frame.c',
  'luma-tv-fade.c',
  'luma-tv-keyboard.c',
  'luma-native-app-updates.c',
  'luma-pane.c',
  'luma-media-fader.c',
  'luma-audio-meter.c',
  'luma-volume-slider.c',
  'luma-mixer-strip.c',
  'luma-media-row.c',
  'luma-segmented-control.c',
  'luma-inspector-section.c',
  'luma-histogram.c',
  'luma-curve-editor.c',
  'luma-color-well.c',
  'luma-context.c',
  'luma-surface-backdrop.c',
  'luma-window-shape.c',
  'luma-window-capture.c',
  'luma-restore.c',
  'luma-save-sheet.c',
  'luma-ui-init.c',
)

# A part joins the library, and its header the introspected sources, once its
# implementation (same stem, .c) exists; until then only the header installs.
fs = import('fs')
ui_part_sources = []
ui_part_gir_headers = []
foreach header : ui_part_headers
  stem = fs.stem(header)
  if fs.exists(stem + '.c')
    ui_part_sources += files(stem + '.c')
    ui_part_gir_headers += header
  endif
endforeach
ui_sources += ui_part_sources

ui_resources = gnome.compile_resources(
  'luma-ui-resources',
  'luma-ui.gresource.xml',
  source_dir: '.',
  c_name: 'luma_ui',
)

ui_inc = include_directories('.', '../semantics')
ui_lib = library(
  'luma-ui-1',
  ui_sources,
  wayland_protocol_sources,
  ui_resources,
  version: '0.1.0',
  soversion: '0',
  c_args: ui_c_args,
  dependencies: [glib_dep, gobject_dep, gio_dep, gio_unix_dep, gtk_dep, adw_dep, wayland_client_dep,
                 x11_dep, semantics_dep, appearance_dep,
                 meson.get_compiler('c').find_library('m', required: false)],
  include_directories: ui_inc,
  install: true,
)

ui_dep = declare_dependency(
  link_with: ui_lib,
  include_directories: ui_inc,
  dependencies: [gtk_dep, adw_dep, semantics_dep],
)

install_headers(ui_headers, ui_part_headers, subdir: 'luma-1/luma-ui')

pkg.generate(
  ui_lib,
  name: 'Luma UI',
  description: 'Adaptive GTK and libadwaita application framework for Luma',
  filebase: 'luma-ui-1',
  subdirs: 'luma-1/luma-ui',
  requires: ['gtk4', 'libadwaita-1', 'luma-semantics-1'],
)

if build_introspection
  ui_gir = gnome.generate_gir(
    ui_lib,
    sources: ui_sources + ui_headers + ui_part_gir_headers,
    namespace: 'LumaUI',
    nsversion: '1',
    identifier_prefix: 'Luma',
    symbol_prefix: 'luma',
    includes: ['Gtk-4.0', 'Adw-1', semantics_gir[0]],
    header: 'luma-ui.h',
    dependencies: semantics_dep,
    install: true,
  )
endif
