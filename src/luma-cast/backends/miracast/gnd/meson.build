# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Project Luma contributors
#
# Build rules for the sources vendored from GNOME Network Displays. The
# sources themselves are upstream files (see README.md and MODIFICATIONS.md);
# this file is Luma's, replacing upstream's src/meson.build and
# src/wfd/meson.build, which also build the GTK application and daemon.

gnd_config = configuration_data()
gnd_config.set_quoted('PACKAGE_VERSION', meson.project_version())
gnd_config.set_quoted('GETTEXT_PACKAGE', 'luma-cast-miracast')
gnd_config.set('HAVE_AVAHI', 1)
configure_file(output: 'gnome-network-displays-config.h', configuration: gnd_config)

gnd_enums = gnome.mkenums_simple('nd-enum-types', sources: files('nd-sink.h'))

gnd_sources = files(
  'wfd/wfd-audio-codec.c',
  'wfd/wfd-client.c',
  'wfd/wfd-media-factory.c',
  'wfd/wfd-media.c',
  'wfd/wfd-params.c',
  'wfd/wfd-resolution.c',
  'wfd/wfd-server.c',
  'wfd/wfd-session-pool.c',
  'wfd/wfd-video-codec.c',
  'nd-dummy-wfd-sink.c',
  'nd-firewalld.c',
  'nd-provider.c',
  'nd-sink.c',
  'nd-uri-helpers.c',
  'nd-wfd-mice-provider.c',
  'nd-wfd-mice-sink.c',
  'nd-wfd-p2p-provider.c',
  'nd-wfd-p2p-sink.c',
)

gnd_deps = [
  gio_dep,
  gst_dep,
  gst_video_dep,
  gst_rtsp_dep,
  gst_rtsp_server_dep,
  libnm_dep,
  avahi_client_dep,
  avahi_gobject_dep,
]

gnd_inc = include_directories('.')

gnd_lib = static_library('gnd',
  gnd_sources, gnd_enums,
  include_directories: gnd_inc,
  dependencies: gnd_deps,
  c_args: ['-DG_LOG_DOMAIN="Gnd"'],
)

gnd_dep = declare_dependency(
  link_with: gnd_lib,
  include_directories: gnd_inc,
  sources: gnd_enums[1],
  dependencies: gnd_deps,
)

install_data('data/Luma-WiFi-Display.xml',
  install_dir: get_option('firewalld_zone_dir') != '' ? get_option('firewalld_zone_dir') : get_option('prefix') / 'lib' / 'firewalld' / 'zones',
)
