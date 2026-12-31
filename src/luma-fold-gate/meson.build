project('luma-fold-gate', version: '0.2.0', meson_version: '>= 1.3.0')
python = import('python').find_installation('python3')
python.install_sources('luma_fold_gate/__init__.py', 'luma_fold_gate/gate.py', 'luma_fold_gate/policy.py',
                       'luma_fold_gate/posture.py', subdir: 'luma_fold_gate')
prefix = get_option('prefix')
install_data('data/luma-fold-gate.service', install_dir: prefix / 'lib/systemd/system')
install_data('data/50-luma-fold-gate.conf', install_dir: prefix / 'lib/systemd/logind.conf.d')
install_data('data/71-luma-fold-gate.rules', install_dir: prefix / 'lib/udev/rules.d')
install_data('data/luma-fold-gate.in', install_dir: get_option('libexecdir'), rename: 'luma-fold-gate',
             install_mode: 'rwxr-xr-x')
