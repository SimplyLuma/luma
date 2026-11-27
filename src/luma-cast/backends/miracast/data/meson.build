# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Project Luma contributors

data_conf = configuration_data()
data_conf.set('libexecdir', libexecdir)
data_conf.set('slice', get_option('cast_slice'))

install_data('miracast.backend',
  install_dir: datadir / 'luma-cast' / 'backends')

configure_file(
  input: 'org.projectluma.Cast1.Backend.Miracast.service.in',
  output: 'org.projectluma.Cast1.Backend.Miracast.service',
  configuration: data_conf,
  install_dir: datadir / 'dbus-1' / 'services')

user_unit_dir = get_option('systemd_user_unit_dir')
if user_unit_dir == ''
  user_unit_dir = get_option('prefix') / 'lib' / 'systemd' / 'user'
endif
configure_file(
  input: 'luma-cast-backend-miracast.service.in',
  output: 'luma-cast-backend-miracast.service',
  configuration: data_conf,
  install_dir: user_unit_dir)
