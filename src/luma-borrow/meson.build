# luma-borrow-view and the pixel library. luma-borrowd is Rust and built by cargo.
project('luma-borrow', 'c', version: '0.1.0', license: 'Apache-2.0',
  default_options: ['c_std=gnu11', 'warning_level=2', 'buildtype=debugoptimized', 'b_ndebug=false'])

wayland = dependency('wayland-client', version: '>=1.23')
protocols = dependency('wayland-protocols', version: '>=1.43').get_variable('pkgdatadir')
scanner = find_program('wayland-scanner')
threads = dependency('threads')
codec_deps = [dependency('libzstd'), dependency('libturbojpeg', version: '>=3.0'), threads]

generated = []
foreach p : ['stable/xdg-shell/xdg-shell', 'stable/viewporter/viewporter', 'stable/tablet/tablet-v2',
    'staging/fractional-scale/fractional-scale-v1', 'staging/cursor-shape/cursor-shape-v1',
    'staging/xdg-toplevel-tag/xdg-toplevel-tag-v1', 'unstable/idle-inhibit/idle-inhibit-unstable-v1',
    'unstable/text-input/text-input-unstable-v3']
  name = p.split('/')[-1]
  xml = protocols / p + '.xml'
  generated += custom_target(name + '-h', input: xml, output: name + '-client-protocol.h',
    command: [scanner, 'client-header', '@INPUT@', '@OUTPUT@'])
  generated += custom_target(name + '-c', input: xml, output: name + '-protocol.c',
    command: [scanner, 'private-code', '@INPUT@', '@OUTPUT@'])
endforeach

pixels_dir = 'pixels'
pixels_inc = include_directories(pixels_dir)
pixels = static_library('luma-borrow-pixels', pixels_dir / 'pool.c', pixels_dir / 'encode.c', pixels_dir / 'decode.c',
  dependencies: codec_deps, override_options: ['optimization=3'])
pixels_dep = declare_dependency(link_with: pixels, include_directories: pixels_inc, dependencies: codec_deps)

executable('luma-borrow-view', 'view/main.c', 'view/picture.c', 'view/window.c', 'view/seat.c', 'view/sandbox.c', 'view/wire.c', generated,
  dependencies: [wayland, dependency('libseccomp'), pixels_dep], install: true, install_dir: get_option('libexecdir'))

test('pixels', executable('test-pixels', pixels_dir / 'tests/test-pixels.c', dependencies: pixels_dep),
  args: [meson.current_source_dir() / pixels_dir / 'tests/golden'], timeout: 300)
test('wire', executable('test-wire', 'view/tests/test-wire.c', 'view/wire.c'),
  args: files('proto/tests/golden/host.hex'))
