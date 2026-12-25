# SPDX-License-Identifier: Apache-2.0
# The Hop viewer (org.projectluma.Hop): the Hop window around the remote view.
project('luma-hop-viewer', 'c',
  version: '0.1.0',
  meson_version: '>= 1.3',
  default_options: ['c_std=gnu11', 'warning_level=2'])

glib_dep = dependency('glib-2.0', version: '>= 2.80')
gio_dep = dependency('gio-2.0', version: '>= 2.80')

subdir('remote-view')
subdir('data')

hop_model_lib = static_library('hop-model', 'src/hop-model.c', dependencies: [glib_dep])
hop_model_dep = declare_dependency(link_with: hop_model_lib, include_directories: include_directories('src'),
  dependencies: [glib_dep])

test('hop-model', executable('test-model', 'tests/test-model.c', dependencies: hop_model_dep), suite: 'viewer')

hop_session_lib = static_library('hop-session', 'src/hop-session.c', 'src/hop-inhibit.c',
  dependencies: [hop_model_dep, gio_dep])
hop_session_dep = declare_dependency(link_with: hop_session_lib, dependencies: [hop_model_dep, gio_dep],
  include_directories: include_directories('src'))
test('hop-session', executable('test-session', 'tests/test-session.c', dependencies: hop_session_dep),
  suite: 'viewer', timeout: 60)

# The app: the LumaUI window around the remote view.
gnome = import('gnome')
hop_resources = gnome.compile_resources('hop-resources', 'src/res/hop-viewer.gresource.xml',
  source_dir: 'src/res', c_name: 'hop')
viewer_deps = [hop_session_dep, luma_hop_remote_view_dep,
  dependency('libadwaita-1', version: '>= 1.6'),
  dependency('luma-ui-1'),
  dependency('json-glib-1.0'),
  meson.get_compiler('c').find_library('m', required: false)]
test_window = executable('test-window', 'tests/test-window.c', 'src/hop-window.c', 'src/hop-pull.c', hop_resources,
  dependencies: viewer_deps)
test('hop-window', test_window,
  env: {'LUMA_HOP_VIEWER_FIXTURE': meson.current_source_dir() / 'tests/fixtures/hop-viewer.json',
        'LUMA_PRESENTATION_MODE': 'windowed', 'GSK_RENDERER': 'cairo'},
  suite: 'viewer', timeout: 120)
# phone: the drawer grows with Special keys and Display (mockup .hp-grow)
test('hop-window-phone', test_window,
  env: {'LUMA_HOP_VIEWER_FIXTURE': meson.current_source_dir() / 'tests/fixtures/hop-viewer.json',
        'LUMA_DEVICE_CLASS': 'handheld', 'GSK_RENDERER': 'cairo'},
  suite: 'viewer', timeout: 120)
test('hop-tv', executable('test-tv', 'tests/test-tv.c', 'src/hop-window.c', 'src/hop-pull.c', hop_resources,
    dependencies: viewer_deps),
  env: {'LUMA_HOP_VIEWER_FIXTURE': meson.current_source_dir() / 'tests/fixtures/hop-viewer.json',
        'LUMA_POSTURE': 'tv', 'GSK_RENDERER': 'cairo'},
  suite: 'viewer', timeout: 120)
test_client = executable('test-client', 'tests/test-client.c', 'src/hop-window.c', 'src/hop-pull.c', hop_resources,
  dependencies: viewer_deps)
test('hop-client', test_client, env: {'LUMA_PRESENTATION_MODE': 'windowed', 'LUMA_DEVICE_CLASS': 'desktop',
                                      'GSK_RENDERER': 'cairo'},
  suite: 'viewer', timeout: 60)
test('hop-client-phone', test_client, env: {'LUMA_DEVICE_CLASS': 'handheld', 'GSK_RENDERER': 'cairo'},
  suite: 'viewer', timeout: 60)
hop_viewer_exe = executable('luma-hop-viewer', 'src/main.c', 'src/hop-window.c', 'src/hop-pull.c', hop_resources,
  dependencies: viewer_deps,
  c_args: ['-DG_LOG_DOMAIN="luma-hop-viewer"'],
  install: true,
  install_dir: get_option('libexecdir'))
test('hop-app', executable('test-app', 'tests/test-app.c', dependencies: gio_dep),
  env: {'LUMA_HOP_VIEWER_BIN': hop_viewer_exe.full_path(), 'GSK_RENDERER': 'cairo'},
  depends: hop_viewer_exe, suite: 'viewer', timeout: 60)
