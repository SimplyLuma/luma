# SPDX-License-Identifier: MPL-2.0
project('luma-cast', version: '0.1.0', meson_version: '>= 1.3.0')

python = import('python').find_installation('python3')
gnome = import('gnome')

python.install_sources(
  'luma_cast/__init__.py', 'luma_cast/audio.py', 'luma_cast/backends.py', 'luma_cast/cli.py',
  'luma_cast/compose.py', 'luma_cast/dbus.py', 'luma_cast/devices.py', 'luma_cast/displays.py',
  'luma_cast/encoders.py', 'luma_cast/frames.py', 'luma_cast/guard.py', 'luma_cast/journal.py',
  'luma_cast/mutter.py', 'luma_cast/pipeline.py', 'luma_cast/probe.py', 'luma_cast/service.py',
  'luma_cast/session.py', 'luma_cast/state.py',
  subdir: 'luma_cast')

datadir = get_option('datadir')
install_data('bin/luma-cast-service', install_dir: get_option('libexecdir'), install_mode: 'rwxr-xr-x')
install_data('bin/luma-cast', install_dir: get_option('bindir'), install_mode: 'rwxr-xr-x')
install_data('data/dbus/org.projectluma.Cast1.xml', 'data/dbus/org.projectluma.Cast1.Backend.xml',
             install_dir: datadir / 'dbus-1/interfaces')
install_data('data/dbus-services/org.projectluma.Cast1.service', install_dir: datadir / 'dbus-1/services')
install_data('data/systemd/luma-cast.service', install_dir: get_option('prefix') / 'lib/systemd/user')
# Same name as luma-shell-state's person-session drop-in, which it replaces: the core and every
# backend (luma-cast-.service.d) run in the first-boot setup session, not for the greeter.
userunitdir = get_option('prefix') / 'lib/systemd/user'
install_data('data/systemd/10-luma-person-session.conf', install_dir: userunitdir / 'luma-cast.service.d')
install_symlink('10-luma-person-session.conf', install_dir: userunitdir / 'luma-cast-.service.d',
                pointing_to: '../luma-cast.service.d/10-luma-person-session.conf')
install_data('data/glib-2.0/org.projectluma.cast.gschema.xml', install_dir: datadir / 'glib-2.0/schemas')
install_emptydir(datadir / 'luma-cast/backends')

# Test receiver, packaged separately (luma-cast-loopback).
install_data('backends/loopback/luma_cast_loopback.py', install_dir: get_option('libexecdir') / 'luma-cast',
             rename: 'luma-cast-loopback', install_mode: 'rwxr-xr-x')
install_data('backends/loopback/data/loopback.backend', install_dir: datadir / 'luma-cast/test-backends')
install_data('backends/loopback/data/org.projectluma.Cast1.Backend.Loopback.service', install_dir: datadir / 'dbus-1/services')
