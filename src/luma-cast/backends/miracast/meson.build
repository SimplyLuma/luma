# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Project Luma contributors

project('luma-cast-miracast', 'c',
  version: '0.1.0',
  license: 'GPL-3.0-or-later',
  meson_version: '>= 1.0',
  default_options: ['c_std=gnu11', 'warning_level=1'],
)

gnome = import('gnome')

cc = meson.get_compiler('c')
add_project_arguments(cc.get_supported_arguments([
  '-Wno-unused-parameter',
  '-Wno-missing-field-initializers',
  '-Wno-sign-compare',
  '-Wno-deprecated-declarations',
]), language: 'c')

glib_dep = dependency('glib-2.0', version: '>= 2.74')
gio_dep = dependency('gio-2.0')
gio_unix_dep = dependency('gio-unix-2.0')
gst_dep = dependency('gstreamer-1.0', version: '>= 1.20')
gst_app_dep = dependency('gstreamer-app-1.0')
gst_video_dep = dependency('gstreamer-video-1.0')
gst_rtsp_dep = dependency('gstreamer-rtsp-1.0')
gst_rtsp_server_dep = dependency('gstreamer-rtsp-server-1.0')
libnm_dep = dependency('libnm', version: '>= 1.16')
avahi_client_dep = dependency('avahi-client')
avahi_gobject_dep = dependency('avahi-gobject')
json_glib_dep = dependency('json-glib-1.0')
m_dep = cc.find_library('m', required: false)

# Next to the other Luma Cast backends (/usr/libexec/luma-cast/luma-cast-<name>)
libexecdir = get_option('prefix') / get_option('libexecdir') / 'luma-cast'
datadir = get_option('prefix') / get_option('datadir')

subdir('gnd')
subdir('src')
subdir('data')
subdir('tests')
