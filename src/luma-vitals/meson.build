project('luma-vitals', version: '0.1.0', meson_version: '>= 1.3.0')
python = import('python').find_installation('python3')
python.install_sources('luma_vitals/__init__.py', 'luma_vitals/agents.py', 'luma_vitals/battery_cli.py',
                       'luma_vitals/cli.py', 'luma_vitals/crashes.py', 'luma_vitals/detectors.py',
                       'luma_vitals/power.py', 'luma_vitals/memory_feedback.py',
                       'luma_vitals/memory_policy.py', 'luma_vitals/names.py',
                       'luma_vitals/sampler.py', 'luma_vitals/service.py', 'luma_vitals/session_bus.py',
                       'luma_vitals/store.py',
                       subdir: 'luma_vitals')
install_data('data/luma-vitals.service', install_dir: get_option('prefix') / 'lib/systemd/user')
install_data('data/luma-vitals-daemon.in', install_dir: get_option('libexecdir'), rename: 'luma-vitals',
             install_mode: 'rwxr-xr-x')
install_data('data/luma-vitals.in', install_dir: get_option('bindir'), rename: 'luma-vitals',
             install_mode: 'rwxr-xr-x')

# Energy counters (ADR-026 §8): system-wide, packaged as luma-vitals-energy.
# RAPL is root-only since CVE-2020-8694; this publishes ten-second averages,
# which carry no side channel, where a person's session can read them.
install_data('energy/luma-vitals-energy', install_dir: get_option('libexecdir'),
             install_mode: 'rwxr-xr-x')
install_data('energy/luma-vitals-energy.service',
             install_dir: get_option('prefix') / 'lib/systemd/system')

# Power guard (ADR-046 §5): system-wide, packaged as luma-vitals-power-guard.
# Steps Performance down to Balanced on battery and puts the person's choice
# back when power returns, through the power-profiles D-Bus API only.
install_data('power-guard/luma-vitals-power-guard', install_dir: get_option('libexecdir'),
             install_mode: 'rwxr-xr-x')
install_data('power-guard/luma-vitals-power-guard.service',
             install_dir: get_option('prefix') / 'lib/systemd/system')
# Lid guard, in the same package: a computer that cannot stay asleep with its
# lid closed (failed or instant-wake sleeps, no sleep, over its temperature
# limit) hibernates, or powers off cleanly.
install_data('power-guard/luma-vitals-lid-guard', install_dir: get_option('libexecdir'),
             install_mode: 'rwxr-xr-x')
install_data('power-guard/luma-vitals-lid-guard.service',
             install_dir: get_option('prefix') / 'lib/systemd/system')
install_data('power-guard/luma-vitals-lid-guard.catalog',
             install_dir: get_option('prefix') / 'lib/systemd/catalog')

# Wi-Fi power: system-wide, packaged as luma-vitals-wifi-power. 802.11 power
# save off on mains power and while a latency hold is held (Glide, Hop, Beam,
# calls), on when idle on battery; plus the known-bad Wi-Fi hardware table.
install_data('wifi-power/luma-vitals-wifi-power', install_dir: get_option('libexecdir'),
             install_mode: 'rwxr-xr-x')
install_data('wifi-power/luma-wifi-latency', install_dir: get_option('bindir'), install_mode: 'rwxr-xr-x')
install_data('wifi-power/luma-vitals-wifi-power.service',
             install_dir: get_option('prefix') / 'lib/systemd/system')
install_data('wifi-power/luma-vitals-wifi-power.tmpfiles', install_dir: get_option('prefix') / 'lib/tmpfiles.d',
             rename: 'luma-vitals-wifi-power.conf')
install_data('wifi-power/org.projectluma.WifiPower1.conf', install_dir: get_option('datadir') / 'dbus-1/system.d')
install_data('wifi-power/quirks.toml', install_dir: get_option('datadir') / 'luma/wifi-power')

# Charger mode: system-wide, packaged as luma-vitals-charger. A boot the
# bootloader started for a charger (androidboot.mode=charger) gets
# luma-charger.target instead of the session.
install_data('charger/luma-charger', install_dir: get_option('libexecdir'), install_mode: 'rwxr-xr-x')
install_data('charger/luma-charger-generator', install_dir: get_option('prefix') / 'lib/systemd/system-generators',
             install_mode: 'rwxr-xr-x')
install_data('charger/luma-charger.target', 'charger/luma-charger.service',
             install_dir: get_option('prefix') / 'lib/systemd/system')

# Crash evidence (ADR-026 §6): system-wide, packaged as luma-vitals-crash-evidence.
prefix_lib = get_option('prefix') / 'lib'
install_data('crash-evidence/luma-crash-evidence', install_dir: get_option('libexecdir'),
             install_mode: 'rwxr-xr-x')
install_data('crash-evidence/luma-crash-evidence-intel', install_dir: get_option('libexecdir'),
             install_mode: 'rwxr-xr-x')
install_data('crash-evidence/luma-crash-evidence.service', install_dir: prefix_lib / 'systemd/system')
install_data('crash-evidence/luma-crash-evidence.catalog', install_dir: prefix_lib / 'systemd/catalog')
install_data('crash-evidence/60-luma-crash-evidence-journald.conf', install_dir: prefix_lib / 'systemd/journald.conf.d',
             rename: '60-luma-crash-evidence.conf')
install_data('crash-evidence/60-luma-crash-evidence-sysctl.conf', install_dir: prefix_lib / 'sysctl.d',
             rename: '60-luma-crash-evidence.conf')
install_data('crash-evidence/60-luma-crash-evidence-kargs.toml', install_dir: prefix_lib / 'bootc/kargs.d',
             rename: '60-luma-crash-evidence.toml')
install_data('crash-evidence/60-luma-crash-evidence-watchdog.conf', install_dir: prefix_lib / 'systemd/system.conf.d',
             rename: '60-luma-crash-evidence-watchdog.conf')

# Memory guard (ADR-026 §7): system-wide, packaged as luma-vitals-memory-guard.
foreach slice : ['app.slice', 'luma-background.slice']
  install_data('memory-guard/60-luma-oomd-swap.conf', install_dir: prefix_lib / 'systemd/user' / (slice + '.d'))
endforeach
install_data('memory-guard/60-luma-zram-zstd.conf', install_dir: prefix_lib / 'systemd/zram-generator.conf.d')
install_data('memory-guard/60-luma-compositor-memory.conf',
             install_dir: prefix_lib / 'systemd/user/org.gnome.Shell@.service.d')
# A soft per-app ceiling (MemoryHigh) for app scopes, app services and the
# containers universal packages run in.
foreach unit : ['app-.scope', 'libpod-.scope']
  install_data('memory-guard/40-luma-app-memory.conf', install_dir: prefix_lib / 'systemd/user' / (unit + '.d'))
endforeach
install_data('memory-guard/40-luma-app-memory-service.conf', install_dir: prefix_lib / 'systemd/user/app-.service.d',
             rename: '40-luma-app-memory.conf')
install_data('memory-guard/60-luma-memory.sysctl', install_dir: prefix_lib / 'sysctl.d', rename: '60-luma-memory.conf')
install_data('memory-guard/luma_oomd.cil', install_dir: get_option('datadir') / 'selinux/packages')
