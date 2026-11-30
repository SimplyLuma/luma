# SPDX-License-Identifier: Apache-2.0
# The Hop viewer (org.projectluma.Hop): the Hop window around the remote view.
project('luma-hop-viewer', 'c',
  version: '0.1.0',
  meson_version: '>= 1.3',
  default_options: ['c_std=gnu11', 'warning_level=2'])

glib_dep = dependency('glib-2.0', version: '>= 2.80')
gio_dep = dependency('gio-2.0', version: '>= 2.80')

subdir('remote-view')

hop_model_lib = static_library('hop-model', 'src/hop-model.c', dependencies: [glib_dep])
hop_model_dep = declare_dependency(link_with: hop_model_lib, include_directories: include_directories('src'),
  dependencies: [glib_dep])

test('hop-model', executable('test-model', 'tests/test-model.c', dependencies: hop_model_dep), suite: 'viewer')
