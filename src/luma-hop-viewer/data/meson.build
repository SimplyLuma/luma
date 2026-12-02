# SPDX-License-Identifier: Apache-2.0
# Desktop identity of org.projectluma.Hop: the desktop file (window tracking and the shortcuts-inhibitor permission
# key org.projectluma.Hop.desktop), D-Bus activation, AppStream metadata and the app icon.
app_id = 'org.projectluma.Hop'
data_conf = configuration_data()
data_conf.set('libexecdir', get_option('prefix') / get_option('libexecdir'))

desktop_file = configure_file(input: app_id + '.desktop.in', output: app_id + '.desktop', configuration: data_conf,
  install_dir: get_option('datadir') / 'applications')
configure_file(input: app_id + '.service.in', output: app_id + '.service', configuration: data_conf,
  install_dir: get_option('datadir') / 'dbus-1' / 'services')
install_data(app_id + '.metainfo.xml', install_dir: get_option('datadir') / 'metainfo')
install_data('icons/hicolor/scalable/apps' / app_id + '.svg',
  install_dir: get_option('datadir') / 'icons' / 'hicolor' / 'scalable' / 'apps')

desktop_file_validate = find_program('desktop-file-validate', required: false)
if desktop_file_validate.found()
  test('desktop-file', desktop_file_validate, args: [desktop_file], suite: ['viewer', 'data'])
endif
appstreamcli = find_program('appstreamcli', required: false)
if appstreamcli.found()
  test('metainfo', appstreamcli, args: ['validate', '--no-net', '--explain', files(app_id + '.metainfo.xml')],
    suite: ['viewer', 'data'])
endif
python3 = find_program('python3', required: false)
if python3.found()
  test('app-icon', python3, args: [files('check-app-icon.py'), files('icons/hicolor/scalable/apps' / app_id + '.svg')],
    suite: ['viewer', 'data'])
endif
