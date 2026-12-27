files_headers = files('luma-files.h', 'luma-files-tokens.h')
files_sources = files('luma-files-rules.c', 'luma-files-item.c', 'luma-files-folder.c', 'luma-files-picture.c')

files_inc = include_directories('.')
files_lib = library(
  'luma-files-1',
  files_sources,
  version: '0.1.0',
  soversion: '0',
  dependencies: [glib_dep, gobject_dep, gio_dep],
  include_directories: files_inc,
  c_args: ['-DG_LOG_DOMAIN="LumaFiles"', '-Wno-unused-parameter'],
  gnu_symbol_visibility: 'default',
  install: true,
)

files_dep = declare_dependency(
  link_with: files_lib,
  include_directories: files_inc,
  dependencies: [gio_dep],
)

install_headers(files_headers, subdir: 'luma-1/luma-files')

pkg.generate(
  files_lib,
  name: 'Luma Files',
  description: 'How a file looks, is called and is ordered',
  filebase: 'luma-files-1',
  subdirs: 'luma-1/luma-files',
  requires: ['gio-2.0'],
)

if build_introspection
  files_gir = gnome.generate_gir(
    files_lib,
    sources: files_sources + files_headers,
    namespace: 'LumaFiles',
    nsversion: '1',
    identifier_prefix: 'LumaFiles',
    symbol_prefix: 'luma_files',
    includes: ['GLib-2.0', 'GObject-2.0', 'Gio-2.0'],
    header: 'luma-files.h',
    install: true,
  )
endif
