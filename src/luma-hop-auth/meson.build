project('luma-hop-auth', version: '0.1.0', meson_version: '>= 1.3.0')
python = import('python').find_installation('python3')
prefix = get_option('prefix')
python.install_sources('luma_hop_auth/__init__.py', 'luma_hop_auth/daemon.py', 'luma_hop_auth/pam.py',
                       'luma_hop_auth/policy.py', 'luma_hop_auth/system.py', subdir: 'luma_hop_auth')
install_data('data/luma-hop-auth.in', install_dir: get_option('libexecdir'), rename: 'luma-hop-auth',
             install_mode: 'rwxr-xr-x')
install_data('data/luma-hop-auth.service', 'data/luma-hop-auth.socket',
             install_dir: prefix / 'lib/systemd/system')
install_data('data/luma-hop-auth.sysusers', install_dir: prefix / 'lib/sysusers.d', rename: 'luma-hop.conf')
install_data('data/org.projectluma.HopAuth1.service', install_dir: get_option('datadir') / 'dbus-1/system-services')
install_data('data/org.projectluma.HopAuth1.conf', install_dir: get_option('datadir') / 'dbus-1/system.d')
install_data('data/org.projectluma.hop.policy', install_dir: get_option('datadir') / 'polkit-1/actions')
install_data('data/luma-hop', install_dir: get_option('sysconfdir') / 'pam.d')
install_data('data/luma_hop_auth.cil', install_dir: get_option('datadir') / 'selinux/packages')
