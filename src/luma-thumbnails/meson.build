project('luma-thumbnails', 'c', version: '0.1.0', license: 'Apache-2.0',
  default_options: ['c_std=c17', 'warning_level=2', 'werror=true'])
gio = dependency('gio-unix-2.0')
desktop = dependency('gnome-desktop-4')
pixbuf = dependency('gdk-pixbuf-2.0')
libexecdir = get_option('prefix') / get_option('libexecdir')
service = executable('luma-thumbnails', 'luma-thumbnails.c', dependencies: [gio, desktop, pixbuf],
  c_args: ['-DG_LOG_DOMAIN="luma-thumbnails"', '-Wno-unused-parameter'], install: true, install_dir: libexecdir)
conf = {'libexecdir': libexecdir}
configure_file(input: 'data/luma-thumbnails.service.in', output: 'luma-thumbnails.service',
  configuration: conf, install_dir: get_option('prefix') / 'lib/systemd/user')
configure_file(input: 'data/org.projectluma.Thumbnails1.service.in', output: 'org.projectluma.Thumbnails1.service',
  configuration: conf, install_dir: get_option('datadir') / 'dbus-1/services')
test('service', find_program('dbus-run-session'), timeout: 120,
  args: ['--', find_program('python3'), files('tests/service.py'), service])
