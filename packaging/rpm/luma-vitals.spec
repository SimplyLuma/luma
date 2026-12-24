# SPDX-License-Identifier: Apache-2.0

Name:           luma-vitals
Version:        0.1.0
Release:        1.luma.24%{?dist}
Summary:        What every application and service costs, and when one misbehaves
License:        Apache-2.0 AND MPL-2.0
URL:            https://projectluma.org/vitals
Source0:        luma-vitals.tar.gz
Source1:        LICENSE.md

BuildArch:      noarch
BuildRequires:  meson >= 1.3
BuildRequires:  ninja-build
BuildRequires:  python3-devel >= 3.11
BuildRequires:  systemd-rpm-macros
# The power guard's tests run the guard on a private bus against fakes.
BuildRequires:  dbus-daemon
BuildRequires:  python3-gobject-base
Requires:       python3 >= 3.11
Recommends:     python3-systemd
# Every Luma machine gets the memory guard with Vitals (ADR-026 §7).
Requires:       %{name}-memory-guard = %{version}-%{release}
# Performance must not stay on when the charger comes out (ADR-046 §5); on a
# machine without a battery the guard never switches anything.
Requires:       %{name}-power-guard = %{version}-%{release}
# A phone the bootloader powers on for a charger charges instead of starting;
# anywhere else the generator finds no androidboot.mode=charger and does nothing.
Requires:       %{name}-charger = %{version}-%{release}
# 802.11 power save made Wi-Fi wake once per beacon on mains power (Glide p95
# 101 ms between two laptops); a machine without Wi-Fi gets an idle service.
Requires:       %{name}-wifi-power = %{version}-%{release}
# A laptop's battery report is only complete with the processor's own energy
# counters, which no session may read; a machine without a battery loses
# nothing by having it, and the service stops itself where there is no RAPL.
Recommends:     %{name}-energy = %{version}-%{release}
# systemctl, systemd-run and gdbus, for restarting a runaway background agent
# and telling the person.
Requires:       systemd
Requires:       glib2
# The memory policy's notifications carry Close and Keep Open buttons, and the
# answers arrive as session bus signals.
Requires:       python3-gobject-base

%description
Luma Vitals samples the CPU, memory, swap and I/O of every application and
service in a person's session every 15 seconds, together with the machine's
memory pressure and temperature. It records runaway CPU, memory growth,
idle services holding memory, memory pressure and heat as journal events,
keeps a day of samples and a month of hourly totals locally, and writes an
hourly report. `luma-vitals report` shows what cost the most. A background
agent that grows past 2 GB (or 15% of memory) and keeps growing is restarted
gracefully, and the person is told once.

An app that holds a quarter of memory or keeps growing fast is named in a
notification that offers to close it or keep it open. When memory and swap
are both nearly full, before systemd-oomd would act, the app that is running
away, or else the largest one not in use, is named once more and then closed
gracefully; the focused app, one used in the last ten minutes and one the
person chose to keep open are never closed.

On battery it also records what the machine is drawing: the rate out of the
battery, the charge left and the runtime that implies, the screen, and the
processor's own energy counters where luma-vitals-energy publishes them. Once
a minute it reads what woke the machine, which interrupts arrived, how much
of the time the processor and graphics spent idle, and what is keeping the
machine out of its low-power states. `luma-vitals battery` prints the last run
on battery: average draw, projected runtime, and a ranked list of what spent
the charge. None of it runs on mains power.

%package memory-guard
Summary:        Stop one app's runaway memory from stalling the whole desktop
Requires:       systemd-oomd-defaults
Requires:       zram-generator-defaults
# The CIL module that lets systemd-oomd signal apps in a user namespace.
Requires(post): policycoreutils
Requires(post): selinux-policy-targeted
Requires(postun): policycoreutils

%description memory-guard
System-wide memory policy for Luma: when used memory and swap both pass 90%,
systemd-oomd stops the app or background agent holding the most swap (only
in the apps' and background agents' slices, never the Shell or the session),
and swap on zram is compressed with zstd, which holds about a third more than
the kernel's default lzo-rle, and sized as RAM up to 16 GiB, with reclaim tuned
for it (swappiness 180, no swap readahead, an earlier kswapd). Every app
scope, app service and universal-package container gets a soft 60% memory
ceiling (MemoryHigh), and an SELinux module lets systemd-oomd stop an app in a
user namespace. The compositor has a best-effort 1 GiB memory
protection within the image's uresourced active-session budget, capped there
to 10% of physical RAM. It does not allocate memory or set a hard reservation.

%package energy
Summary:        Let a battery report name what the processor spent
Requires:       python3 >= 3.11

%description energy
The kernel's RAPL counters say how much energy the processor package, its
cores, its graphics and the memory controller have used. They are readable
only by root, because read thousands of times a second they leak what the
processor is doing (CVE-2020-8694). This publishes ten-second averages, which
leak nothing of the sort, to /run/luma-vitals/energy.json, so Luma Vitals can
tell a person that the graphics took four watts of the fourteen their laptop
was drawing. It measures only while the machine is running off its battery; on
mains power it wakes twice a minute to read one file, and on a machine with no
battery, or none of those counters, it does not stay running. It does nothing
else and holds no capability.

%package wifi-power
Summary:        Wi-Fi low latency on mains power and during live sessions
License:        MPL-2.0
Requires:       python3 >= 3.11
Requires:       python3-gobject-base
Requires:       iw
Requires:       dbus-common
Recommends:     upower
Recommends:     NetworkManager
Recommends:     python3-systemd
Requires(post): systemd
Requires(preun): systemd

%description wifi-power
Keeps 802.11 power save off while the computer runs on mains power, and on
battery while a service holds low latency (screen sharing, file transfers,
casting, calls, game streaming), so the radio no longer wakes only once per
beacon. On battery with nothing holding it, power save stays on. A setting
made on a network profile always wins. Holds are taken on the system bus
(org.projectluma.WifiPower1) or with luma-wifi-latency, and end when their
holder exits. A table of Wi-Fi hardware with known power-management faults,
each with its evidence, keeps power save, runtime suspend, D3cold or deep
suspend off where they are known to break the radio.

%package power-guard
Summary:        Step Performance down to Balanced while running on battery
License:        MPL-2.0
Requires:       python3 >= 3.11
Requires:       python3-gobject-base
Requires:       upower
Recommends:     ppd-service
Recommends:     python3-systemd
Requires(post): systemd
Requires(preun): systemd

%description power-guard
When a laptop starts running on its battery with the Performance power mode
on, the power guard switches it to Balanced, and when power returns it puts
back the mode the person chose while plugged in. It never lowers the mode on
mains power, respects a mode the person picks while on battery until the
next time the computer is plugged in, and leaves an application's temporary
hold alone. It switches only through the power-profiles D-Bus API, so the
power mode control always shows the truth, and records every change it makes
as a Luma Vitals event.

It also powers the machine off cleanly when every battery has stayed at 2% or
less and discharging for a minute while plugged in, on a charger that gives
less than the machine draws. UPower acts only on battery, so without this the
battery runs flat and the machine loses power without shutting down.

The lid guard stops a computer from running with its lid closed: when three
sleeps in a row end within 10 seconds, when it stays awake for two minutes
without a sleep starting, or when a thermal zone or battery passes its limit,
it hibernates (where hibernation is configured) or powers off cleanly, logs
why, and the next login says so. An external display, a lid-switch
inhibitor, a lid action of ignore or lock, and an OS update keep it away.

%package charger
Summary:        Charge a phone that was off instead of starting it
License:        MPL-2.0
Requires:       python3 >= 3.11
Requires:       systemd

%description charger
When a charger is plugged into a phone that is off, its bootloader powers it
on and tells the kernel (androidboot.mode=charger). A generator then boots
luma-charger.target instead of the session: no Shell, modem, IMS, Android or
network. The battery level is shown on the boot splash for a few seconds and
on each press of the power key, and the display is off otherwise. Holding the
power key for two seconds starts the phone; when the charger has been gone
for ten seconds the phone powers off, and so it does, cleanly, when the
battery stays at 2% and discharging for a minute on a charger too weak even
for this. The modem, Wi-Fi and compute processors are stopped while it
charges. Every other boot, and every machine without
that bootloader flag, is untouched.

%package crash-evidence
Summary:        Keep the evidence of why a Luma machine last stopped
Requires:       python3 >= 3.11
Recommends:     python3-systemd
# Decodes an Intel Crash Log in the boot error record; absent elsewhere, the
# boot service simply keeps the raw record.
Recommends:     intel-crashlog
Requires(post): systemd
Requires(preun): systemd

%description crash-evidence
System-wide crash evidence for Luma Vitals: the journal is written to disk
every 15 seconds instead of every five minutes, efi_pstore keeps a kernel
panic's last messages for systemd-pstore, a kernel that detects a hard lockup
panics (and so leaves that record) instead of freezing, and a boot service
copies the firmware's Boot Error Record Table — the only trace a firmware
reset leaves — to /var/lib/luma/crash. On Intel machines with iclg installed it
decodes a new Crash Log once, keeps the decoded record and its cause tags beside
the raw one, and says in the journal that the computer restarted unexpectedly
and why. Luma Vitals reports each of these, and unclean shutdowns and crashed
programs, as events.

%prep
%autosetup -n luma-vitals
cp %{SOURCE1} LICENSE.md

%build
%meson
%meson_build

%install
%meson_install
# Enabled by the package itself: a preset only applies on first install.
install -d %{buildroot}%{_userunitdir}/graphical-session.target.wants
ln -s ../luma-vitals.service %{buildroot}%{_userunitdir}/graphical-session.target.wants/luma-vitals.service
install -d %{buildroot}%{_unitdir}/multi-user.target.wants
ln -s ../luma-crash-evidence.service %{buildroot}%{_unitdir}/multi-user.target.wants/luma-crash-evidence.service
ln -s ../luma-vitals-energy.service %{buildroot}%{_unitdir}/multi-user.target.wants/luma-vitals-energy.service
ln -s ../luma-vitals-lid-guard.service %{buildroot}%{_unitdir}/multi-user.target.wants/luma-vitals-lid-guard.service
ln -s ../luma-vitals-wifi-power.service %{buildroot}%{_unitdir}/multi-user.target.wants/luma-vitals-wifi-power.service
# After power-profiles-daemon, which is after multi-user.target.
install -d %{buildroot}%{_unitdir}/graphical.target.wants
ln -s ../luma-vitals-power-guard.service %{buildroot}%{_unitdir}/graphical.target.wants/luma-vitals-power-guard.service

%check
PYTHONPATH=$PWD %{python3} -m unittest discover -s tests -p "test_*.py" -v >unit.log 2>&1 || { cat unit.log; exit 1; }
cat unit.log
# A runner that reaches no tests exits 0 too: the power guard's twelve, run
# against a fake UPower and profiles service, must each have passed.
guard_ok=$(grep -c '(test_power_guard\.PowerGuardTest\.test_[a-z_]*) \.\.\. ok$' unit.log || :)
[ "$guard_ok" -eq 12 ] || { echo "power guard: 12 tests must pass, $guard_ok did" >&2; exit 1; }
lid_ok=$(grep -c '(test_lid_guard\.[A-Za-z]*Test\.test_[a-z_0-9]*) \.\.\. ok$' unit.log || :)
[ "$lid_ok" -eq 26 ] || { echo "lid guard: 26 tests must pass, $lid_ok did" >&2; exit 1; }
wifi_ok=$(grep -c '(test_wifi_power\.[A-Za-z]*Test\.test_[a-z_0-9]*) \.\.\. ok$' unit.log || :)
[ "$wifi_ok" -eq 14 ] || { echo "wifi power: 14 tests must pass, $wifi_ok did" >&2; exit 1; }
grep -q '(test_charger\.ChargerTest\.test_charger_removed_powers_off_after_ten_seconds) \.\.\. ok$' unit.log
order_ok=$(grep -c '(test_unit_order\.UnitOrderTest\.test_[a-z_]*) \.\.\. ok$' unit.log || :)
[ "$order_ok" -eq 4 ] || { echo "unit order: 4 tests must pass, $order_ok did" >&2; exit 1; }
sysctl_ok=$(grep -c '(test_sysctl_defaults\.InotifyTest\.test_[a-z_]*) \.\.\. ok$' unit.log || :)
[ "$sysctl_ok" -eq 2 ] || { echo "sysctl defaults: 2 tests must pass, $sysctl_ok did" >&2; exit 1; }
grep -q '(test_charger\.GeneratorTest\.test_charger_boot_defaults_to_the_charger_target) \.\.\. ok$' unit.log
test -x %{buildroot}%{_prefix}/lib/systemd/system-generators/luma-charger-generator
test -x %{buildroot}%{_libexecdir}/luma-charger
%{python3} -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' %{buildroot}%{_libexecdir}/luma-charger
grep -qx 'Requires=sysinit.target' %{buildroot}%{_unitdir}/luma-charger.target
# The charger boot must not reach the session, the network or timers.
if grep -nE '^(Wants|Requires)=.*(basic|multi-user|graphical|network)' %{buildroot}%{_unitdir}/luma-charger.target; then exit 1; fi
# The audio DSP runs the charger on Qualcomm phones: never stopped.
grep -qx 'IDLE_PROCESSORS = ("modem", "mpss", "wpss", "cdsp")' %{buildroot}%{_libexecdir}/luma-charger
for slice in app.slice luma-background.slice; do
  grep -qx 'ManagedOOMSwap=kill' %{buildroot}%{_userunitdir}/$slice.d/60-luma-oomd-swap.conf
done
grep -qx 'compression-algorithm = zstd' %{buildroot}%{_prefix}/lib/systemd/zram-generator.conf.d/60-luma-zram-zstd.conf
grep -qx 'zram-size = min(ram, 16384)' %{buildroot}%{_prefix}/lib/systemd/zram-generator.conf.d/60-luma-zram-zstd.conf
grep -qx 'vm.swappiness = 180' %{buildroot}%{_prefix}/lib/sysctl.d/60-luma-memory.conf
grep -qx 'vm.page-cluster = 0' %{buildroot}%{_prefix}/lib/sysctl.d/60-luma-memory.conf
grep -qx 'fs.inotify.max_user_instances = 1024' %{buildroot}%{_prefix}/lib/sysctl.d/60-luma-inotify.conf
# A soft ceiling only, named below set-property's 50- so a run-time ceiling wins.
grep -qx 'MemoryHigh=60%%' %{buildroot}%{_userunitdir}/app-.scope.d/40-luma-app-memory.conf
grep -qx 'MemoryHigh=60%%' %{buildroot}%{_userunitdir}/libpod-.scope.d/40-luma-app-memory.conf
grep -qx '\[Service\]' %{buildroot}%{_userunitdir}/app-.service.d/40-luma-app-memory.conf
if grep -qE '^Memory(Max|SwapMax)=' %{buildroot}%{_userunitdir}/app-.s*.d/40-luma-app-memory.conf %{buildroot}%{_userunitdir}/libpod-.scope.d/40-luma-app-memory.conf; then exit 1; fi
grep -qx '(allow systemd_oomd_t self (cap_userns (kill)))' %{buildroot}%{_datadir}/selinux/packages/luma_oomd.cil
test -f %{buildroot}%{python3_sitelib}/luma_vitals/memory_policy.py
test -f %{buildroot}%{python3_sitelib}/luma_vitals/session_bus.py
grep -qx 'MemoryLow=1G' %{buildroot}%{_userunitdir}/org.gnome.Shell@.service.d/60-luma-compositor-memory.conf
# This is reclaim protection, not a cap or a new OOM policy for the Shell.
if grep -qE '^(Memory(Min|High|Max|SwapMax)|ManagedOOM[^=]*)=' %{buildroot}%{_userunitdir}/org.gnome.Shell@.service.d/60-luma-compositor-memory.conf; then exit 1; fi
test -f %{buildroot}%{python3_sitelib}/luma_vitals/agents.py
test -f %{buildroot}%{python3_sitelib}/luma_vitals/power.py
# The averaging window is the whole reason root's counters may be published.
grep -qx 'INTERVAL = 10.0' %{buildroot}%{_libexecdir}/luma-vitals-energy
# A meter that runs where there is nothing to measure is what this work is against.
grep -qx 'IDLE_INTERVAL = 30.0' %{buildroot}%{_libexecdir}/luma-vitals-energy
grep -q 'if not discharging(packs):' %{buildroot}%{_libexecdir}/luma-vitals-energy
grep -qx 'CapabilityBoundingSet=' %{buildroot}%{_unitdir}/luma-vitals-energy.service
grep -qx 'RuntimeDirectory=luma-vitals' %{buildroot}%{_unitdir}/luma-vitals-energy.service
%{python3} -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' %{buildroot}%{_libexecdir}/luma-vitals-energy
%{python3} -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' %{buildroot}%{_libexecdir}/luma-vitals-power-guard
test -x %{buildroot}%{_libexecdir}/luma-vitals-power-guard
grep -qx 'ExecStart=/usr/libexec/luma-vitals-power-guard' %{buildroot}%{_unitdir}/luma-vitals-power-guard.service
grep -qx 'StateDirectory=luma-vitals-power-guard' %{buildroot}%{_unitdir}/luma-vitals-power-guard.service
grep -qx 'WantedBy=graphical.target' %{buildroot}%{_unitdir}/luma-vitals-power-guard.service
test -L %{buildroot}%{_unitdir}/graphical.target.wants/luma-vitals-power-guard.service
%{python3} -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' %{buildroot}%{_libexecdir}/luma-vitals-lid-guard
test -x %{buildroot}%{_libexecdir}/luma-vitals-lid-guard
grep -qx 'ExecStart=/usr/libexec/luma-vitals-lid-guard' %{buildroot}%{_unitdir}/luma-vitals-lid-guard.service
grep -qx 'StateDirectoryMode=0755' %{buildroot}%{_unitdir}/luma-vitals-lid-guard.service
grep -q '^-- 9806f2d68f0547588ac0f27ff6a1a62e$' %{buildroot}%{_prefix}/lib/systemd/catalog/luma-vitals-lid-guard.catalog
# Clean only: never a forced power-off.
if grep -nE -- "--force|'-f'|\"-f\"|poweroff -f|reboot -f" %{buildroot}%{_libexecdir}/luma-vitals-lid-guard; then exit 1; fi
# It switches through the profiles API; it must never drive tuned itself.
if grep -nE 'tuned-adm|com\.redhat\.tuned|/sys/firmware/acpi/platform_profile|energy_performance_preference' %{buildroot}%{_libexecdir}/luma-vitals-power-guard; then exit 1; fi
for helper in luma-vitals-wifi-power; do
  %{python3} -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' %{buildroot}%{_libexecdir}/$helper
done
%{python3} -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' %{buildroot}%{_bindir}/luma-wifi-latency
grep -qx 'CapabilityBoundingSet=CAP_NET_ADMIN' %{buildroot}%{_unitdir}/luma-vitals-wifi-power.service
grep -qx 'BusName=org.projectluma.WifiPower1' %{buildroot}%{_unitdir}/luma-vitals-wifi-power.service
LUMA_WIFI_POWER_QUIRKS=%{buildroot}%{_datadir}/luma/wifi-power/quirks.toml %{python3} %{buildroot}%{_libexecdir}/luma-vitals-wifi-power --check-quirks
grep -qx 'SyncIntervalSec=15s' %{buildroot}%{_prefix}/lib/systemd/journald.conf.d/60-luma-crash-evidence.conf
grep -qx 'kernel.softlockup_panic = 0' %{buildroot}%{_prefix}/lib/sysctl.d/60-luma-crash-evidence.conf
grep -qx 'kernel.hardlockup_panic = 1' %{buildroot}%{_prefix}/lib/sysctl.d/60-luma-crash-evidence.conf
grep -q 'efi_pstore.pstore_disable=0' %{buildroot}%{_prefix}/lib/bootc/kargs.d/60-luma-crash-evidence.toml
# Parse only: py_compile would leave a __pycache__ beside it in the buildroot.
for helper in luma-crash-evidence luma-crash-evidence-intel; do
  %{python3} -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' %{buildroot}%{_libexecdir}/$helper
done
grep -qx 'CapabilityBoundingSet=CAP_SYSLOG' %{buildroot}%{_unitdir}/luma-crash-evidence.service
grep -q '^-- e6f1229b2154445eaaf8f207d149fb1f$' %{buildroot}%{_prefix}/lib/systemd/catalog/luma-crash-evidence.catalog

%post crash-evidence
%sysctl_apply 60-luma-crash-evidence.conf

%post
%sysctl_apply 60-luma-inotify.conf

%post memory-guard
%sysctl_apply 60-luma-memory.conf
/usr/sbin/semodule -i %{_datadir}/selinux/packages/luma_oomd.cil

%postun memory-guard
if [ "$1" -eq 0 ]; then /usr/sbin/semodule -r luma_oomd; fi

%files
%license LICENSE.md
%{_bindir}/luma-vitals
%{_libexecdir}/luma-vitals
%{python3_sitelib}/luma_vitals/
%{_userunitdir}/luma-vitals.service
%{_userunitdir}/graphical-session.target.wants/luma-vitals.service
%{_prefix}/lib/sysctl.d/60-luma-inotify.conf

%files energy
%license LICENSE.md
%{_libexecdir}/luma-vitals-energy
%{_unitdir}/luma-vitals-energy.service
%{_unitdir}/multi-user.target.wants/luma-vitals-energy.service

%post power-guard
%systemd_post luma-vitals-power-guard.service luma-vitals-lid-guard.service

%preun power-guard
%systemd_preun luma-vitals-power-guard.service luma-vitals-lid-guard.service

%postun power-guard
%systemd_postun_with_restart luma-vitals-power-guard.service luma-vitals-lid-guard.service

%post wifi-power
%tmpfiles_create luma-vitals-wifi-power.conf
%systemd_post luma-vitals-wifi-power.service

%preun wifi-power
%systemd_preun luma-vitals-wifi-power.service

%postun wifi-power
%systemd_postun_with_restart luma-vitals-wifi-power.service

%files wifi-power
%license LICENSE.md
%{_libexecdir}/luma-vitals-wifi-power
%{_bindir}/luma-wifi-latency
%{_unitdir}/luma-vitals-wifi-power.service
%{_unitdir}/multi-user.target.wants/luma-vitals-wifi-power.service
%{_tmpfilesdir}/luma-vitals-wifi-power.conf
%{_datadir}/dbus-1/system.d/org.projectluma.WifiPower1.conf
%dir %{_datadir}/luma
%dir %{_datadir}/luma/wifi-power
%{_datadir}/luma/wifi-power/quirks.toml

%files power-guard
%license LICENSE.md
%{_libexecdir}/luma-vitals-power-guard
%{_unitdir}/luma-vitals-power-guard.service
%{_unitdir}/graphical.target.wants/luma-vitals-power-guard.service
%{_libexecdir}/luma-vitals-lid-guard
%{_unitdir}/luma-vitals-lid-guard.service
%{_unitdir}/multi-user.target.wants/luma-vitals-lid-guard.service
%{_prefix}/lib/systemd/catalog/luma-vitals-lid-guard.catalog

%files memory-guard
%license LICENSE.md
%dir %{_userunitdir}/app.slice.d
%{_userunitdir}/app.slice.d/60-luma-oomd-swap.conf
%dir %{_userunitdir}/luma-background.slice.d
%{_userunitdir}/luma-background.slice.d/60-luma-oomd-swap.conf
%dir %{_prefix}/lib/systemd/zram-generator.conf.d
%{_prefix}/lib/systemd/zram-generator.conf.d/60-luma-zram-zstd.conf
%dir %{_userunitdir}/org.gnome.Shell@.service.d
%{_userunitdir}/org.gnome.Shell@.service.d/60-luma-compositor-memory.conf
%dir %{_userunitdir}/app-.scope.d
%{_userunitdir}/app-.scope.d/40-luma-app-memory.conf
%dir %{_userunitdir}/app-.service.d
%{_userunitdir}/app-.service.d/40-luma-app-memory.conf
%dir %{_userunitdir}/libpod-.scope.d
%{_userunitdir}/libpod-.scope.d/40-luma-app-memory.conf
%{_prefix}/lib/sysctl.d/60-luma-memory.conf
%{_datadir}/selinux/packages/luma_oomd.cil

%files charger
%license LICENSE.md
%{_libexecdir}/luma-charger
%{_prefix}/lib/systemd/system-generators/luma-charger-generator
%{_unitdir}/luma-charger.target
%{_unitdir}/luma-charger.service

%files crash-evidence
%license LICENSE.md
%{_libexecdir}/luma-crash-evidence
%{_libexecdir}/luma-crash-evidence-intel
%{_unitdir}/luma-crash-evidence.service
%{_prefix}/lib/systemd/catalog/luma-crash-evidence.catalog
%{_unitdir}/multi-user.target.wants/luma-crash-evidence.service
%{_prefix}/lib/systemd/journald.conf.d/60-luma-crash-evidence.conf
%{_prefix}/lib/sysctl.d/60-luma-crash-evidence.conf
%dir %{_prefix}/lib/bootc
%dir %{_prefix}/lib/bootc/kargs.d
%{_prefix}/lib/bootc/kargs.d/60-luma-crash-evidence.toml

%changelog
* Wed Dec 23 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.24
- power-guard: the battery floor no longer powers off when the kernel can't
  read the battery level. UPower reports that as 0%% and empty.

* Tue Dec 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.23
- power-guard: luma-vitals-power-guard is wanted by graphical.target.
  power-profiles-daemon is ordered after multi-user.target, so the guard
  wanted by that target was in an ordering cycle and systemd dropped its
  start job at boot.
- 60-luma-inotify.conf: fs.inotify.max_user_instances = 1024. The default of
  128 per user ran out at login, and a user path unit failed with EMFILE.

* Sat Dec 19 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.22
- power-guard: add luma-vitals-lid-guard. With the lid closed and no external
  display, lid inhibitor or update, three sleeps in a row that end within
  10 s, 120 s awake without a sleep starting, or a thermal zone or battery
  over its limit hibernates the computer (CanHibernate=yes and a resume
  device) or powers it off cleanly; the next login is told why.

* Sun Dec 06 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.20
- Add luma-vitals-wifi-power: 802.11 power save off on mains power and while
  a service holds low latency (org.projectluma.WifiPower1, luma-wifi-latency),
  on when idle on battery; a network profile's own setting wins. Ships the
  known-bad Wi-Fi hardware table: QCC2072 suspends with s2idle (deep loses
  the chip), WCN6750 and brcmfmac over SDIO keep power save off.

* Sat Nov 28 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.19
- "Holds a quarter of memory", idle-hog and memory-pressure notices, event
  details and the per-unit report count what a unit holds (anonymous, shared
  and unreclaimable kernel memory), not memory.current, which includes the
  page cache. Android's container was reported as holding 4.4 GB, mostly
  file cache.

* Thu Nov 26 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.18
- Memory growth, "using a lot of memory" warnings and agent restarts count
  what a unit holds itself (anonymous and shared memory, and swap), not the
  disk cache its reads and writes left (memory.stat). A service that ran an
  app install was reported as growing by 2.5 GB. A growth notice names the
  disk cache beside it.

* Sun Nov 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.17
- Add luma-vitals-charger: a boot with androidboot.mode=charger gets
  luma-charger.target (sysinit only); the level on the boot splash, display
  off otherwise, power key shows it, a 2 s hold starts the phone from 3%, the
  phone powers off 10 s after the charger is removed or after 60 s at 2% and
  discharging, and the modem, Wi-Fi and compute processors are stopped while
  it charges
- power-guard: power off cleanly when every system battery stays at 2% or
  less and discharging on mains power for 60 s

* Sat Nov 07 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.16
- Memory policy for apps: warn about an app holding a quarter of memory or
  growing fast, with Close and Keep Open; hold a growing app the person is not
  using at its size; when memory and swap are both nearly full, warn once more
  and close the app running away or the largest one not in use, never the
  focused or recently used app
- One notice for an app systemd-oomd stopped, by the app's name (a container
  by what it runs); left to the housekeeping notice when that runs
- memory-guard: zram sized min(ram, 16384), sysctl reclaim tuning for zram,
  a soft 60% MemoryHigh for app scopes, app services and libpod scopes, and a
  CIL module allowing systemd_oomd_t cap_userns kill

* Mon Oct 26 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.15.nightly20261026.1
- Package the October 26 shared source updates.

* Mon Oct 05 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.14.creator20261005.1
- Protect the compositor's resident working set through the active-session
  uresourced budget without introducing a hard reservation or app limit
- Keep the observed Vitals working set below its own reclaim throttle;
  retain bounded 96 MiB high and 192 MiB maximum limits

* Tue Sep 22 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.12
- Add luma-vitals-power-guard: Performance steps down to Balanced when the
  computer starts running on battery, and the mode chosen while plugged in
  comes back when power returns; it never lowers the mode on mains power and
  respects a mode picked on battery until the next time it is plugged in

* Sun Sep 20 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.11
- The energy service now measures only while the machine is running off its
  battery, wakes twice a minute on mains power, and does not stay running on a
  machine that has no battery

* Sun Sep 20 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.10
- Record what a laptop draws on battery: rate, charge left, projected runtime,
  screen and the processor's energy counters, and `luma-vitals battery` to read
  the last run back
- Name what spent it: the busiest applications, what woke the machine most,
  the busiest interrupts, and what is keeping the machine out of its low-power
  states, read once a minute and never on mains power
- Add luma-vitals-energy: ten-second averages of the processor's root-only
  energy counters, published where a person's session can read them

* Fri Sep 18 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.9
- A clean restart is no longer reported as the computer stopping without
  shutting down: the shutdown message is matched from systemd-logind, which
  logs it, and PID 1 stopping the system or wtmp's shutdown record also count
- An unclean stop now says whether a crash record, sleep or neither explains it
* Wed Sep 16 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.8
- An installed app that couldn't open becomes an event with its reason: the
  missing library, the signal or exit status, and its last error lines, from
  luma-capsule-launch's journal entry
* Wed Sep 16 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.7
- Act, not just report: a background agent (run by luma-background, or autostarted with X-Luma-Background-Agent) above 2 GB or 15% of memory that grew in the last 10 minutes is restarted gracefully, once an hour at most, and the person is told once; apps the person uses are never touched
- Add luma-vitals-memory-guard: systemd-oomd stops the app or agent holding the most swap when memory and swap are both over 90% (app.slice and luma-background.slice only), and zram swap uses zstd
- Record each unit's slice with its sample

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.6
- Decode a new Intel Crash Log at boot with iclg: keep the decoded JSON and triage, journal the cause
- Keep each boot's module map (root only) so a later crash's instruction pointer names its module
- Name the Crash Log's cause and the module in the Vitals firmware-crash-record event

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.5
- Panic only on hard lockups; log soft lockups, which can be false positives under load or in VMs

* Tue Sep 15 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.4
- Report unclean shutdowns, kernel and firmware crash records and crashed programs as events
- Add luma-vitals-crash-evidence: 15 s journal sync, efi_pstore, lockup panics, BERT capture at boot
- Do not start in the login screen's greeter session

* Mon Sep 14 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.3
- Count Android apps, which run in a system container outside the session

* Mon Sep 14 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- Count each application and service separately instead of the whole session as one
- Name packaged applications by their app instead of their container id

* Mon Sep 14 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First Vitals: per-unit sampling, five detectors, journal events, hourly reports
