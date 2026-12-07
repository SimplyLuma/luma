# SPDX-License-Identifier: Apache-2.0
project('luma-approvals', 'c', version: '0.1.0', meson_version: '>= 1.3.0', license: 'Apache-2.0',
        default_options: ['c_std=gnu17', 'warning_level=2'])

python = import('python').find_installation('python3')
prefix = get_option('prefix')
datadir = prefix / get_option('datadir')

python.install_sources(
  'luma_approvals/__init__.py',
  'luma_approvals/__main__.py',
  'luma_approvals/app.py',
  'luma_approvals/bus.py',
  'luma_approvals/guard.py',
  'luma_approvals/requests.py',
  subdir: 'luma_approvals',
)

# The program the approver identity names: Python embedded, so /proc/PID/exe is this file (launcher/*.c).
executable('luma-approvals', 'launcher/luma-approvals.c',
  dependencies: [python.dependency(embed: true)],
  install: true,
  install_dir: get_option('libexecdir'))

install_data('data/luma-approvals.service', install_dir: prefix / 'lib' / 'systemd' / 'user')
install_data('data/85-luma-approvals.preset', install_dir: prefix / 'lib' / 'systemd' / 'user-preset')
install_data('data/luma-approvals.conf', install_dir: prefix / 'lib' / 'luma-os' / 'session-shells.d')
install_data('README.md', install_dir: datadir / 'doc' / 'luma-approvals')

test('requests and guard', python,
  args: ['-B', '-m', 'unittest', 'discover', '-s', meson.current_source_dir() / 'tests'],
  env: ['PYTHONPATH=' + meson.current_source_dir()])
