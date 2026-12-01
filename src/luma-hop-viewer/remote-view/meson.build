# SPDX-License-Identifier: Apache-2.0
# The Hop remote view: a GTK4 widget around an RDP client (libfreerdp3). subdir() it and link
# luma_hop_remote_view_dep.

remote_view_deps = [
  dependency('gtk4', version: '>= 4.16'),
  dependency('freerdp3', version: '>= 3.10', include_type: 'system'),
  dependency('freerdp-client3', version: '>= 3.10', include_type: 'system'),
  dependency('winpr3', version: '>= 3.10', include_type: 'system'),
  meson.get_compiler('c').find_library('m', required: false),
]

remote_view_lib = static_library('luma-hop-remote-view',
  'luma-hop-remote-view.c',
  'lhrv-session.c',
  'lhrv-geometry.c',
  'lhrv-keys.c',
  'lhrv-clipfmt.c',
  dependencies: remote_view_deps,
  c_args: ['-DG_LOG_DOMAIN="luma-hop-remote-view"'],
  pic: true,
)

luma_hop_remote_view_dep = declare_dependency(
  link_with: remote_view_lib,
  include_directories: include_directories('.'),
  dependencies: remote_view_deps,
)

subdir('tests')
