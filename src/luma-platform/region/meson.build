xkbregistry_dep = dependency('xkbregistry', version: '>= 1.0')

region_headers = files('luma-region.h')
region_sources = files('luma-region.c')

region_inc = include_directories('.')
region_lib = library(
  'luma-region-1',
  region_sources + files('luma-region-data.c'),
  version: '0.1.0',
  soversion: '0',
  dependencies: [glib_dep, xkbregistry_dep],
  include_directories: region_inc,
  install: true,
)

region_dep = declare_dependency(
  link_with: region_lib,
  include_directories: region_inc,
  dependencies: [glib_dep],
)

install_headers(region_headers, subdir: 'luma-1/luma-region')

pkg.generate(
  region_lib,
  name: 'Luma Region',
  description: 'The languages and keyboard layouts native to a time zone or country',
  filebase: 'luma-region-1',
  subdirs: 'luma-1/luma-region',
  requires: ['glib-2.0'],
)

if build_introspection
  region_gir = gnome.generate_gir(
    region_lib,
    sources: region_sources + region_headers,
    namespace: 'LumaRegion',
    nsversion: '1',
    identifier_prefix: 'LumaRegion',
    symbol_prefix: 'luma_region',
    includes: ['GLib-2.0'],
    header: 'luma-region.h',
    install: true,
  )
endif
