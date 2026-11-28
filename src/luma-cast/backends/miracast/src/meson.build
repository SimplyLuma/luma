# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Project Luma contributors

# A build-time copy of the core's interface (data/org.projectluma.Cast1.Backend.xml,
# MPL-2.0), generated into C; nothing is loaded at runtime.
lc_dbus = gnome.gdbus_codegen('lc-dbus',
  sources: meson.project_source_root() / 'data' / 'org.projectluma.Cast1.Backend.xml',
  interface_prefix: 'org.projectluma.Cast1.',
  namespace: 'LcDBus',
)

# Pure helpers, shared with the unit tests
lc_util_lib = static_library('lc-util',
  'lc-errors.c', 'lc-info.c', 'lc-wfd-ie.c', 'lc-wps.c', 'lc-lcf1.c',
  dependencies: [gnd_dep, json_glib_dep, gst_app_dep],
  c_args: ['-DG_LOG_DOMAIN="LumaCastMiracast"'],
)
lc_util_dep = declare_dependency(
  link_with: lc_util_lib,
  include_directories: include_directories('.'),
  dependencies: [gnd_dep, json_glib_dep, gst_app_dep],
)

executable('luma-cast-miracast',
  'main.c',
  'lc-backend.c',
  'lc-cli.c',
  'lc-secret-agent.c',
  'lc-service.c',
  'lc-session.c',
  lc_dbus,
  dependencies: [lc_util_dep, gio_unix_dep, m_dep],
  install: true,
  install_dir: libexecdir,
)
