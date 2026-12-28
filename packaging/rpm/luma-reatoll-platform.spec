# SPDX-License-Identifier: Apache-2.0
# Realme 6 Pro (reatoll) platform services for Luma: the postmarketOS
# msm-firmware-loader (MIT) that mounts the stock firmware partitions
# (including the dynamic vendor partition inside super, mapped by
# make-dynpart-mappings) and points the kernel firmware loader at them,
# the FastRPC udev rule, and the enablement of the Qualcomm remoteproc
# services: rmtfs and tqftpserv (luma-qcom-userspace) and the hexagonrpcd
# FastRPC servers. No pd-mapper: the reatoll kernel carries
# CONFIG_QCOM_PD_MAPPER=y and the in-kernel protection domain mapper
# already answers servreg-loc. Also the reatoll first-boot hardware
# bring-up from the postmarketOS work: the sm8250 audio UCM, the socinfo
# values and registry symlink the ADSP sensor firmware needs, the Oplus
# sensor-devinfo modprobe softdep, the GPU devfreq floor and the libssc
# accelerometer mount matrix. The modem boot chain is deterministic
# (v4, session 57): luma-modem-bringup first WAITS for the remoteproc
# sysfs registration (the udev coldplug race once made it run 1s too
# early: no modem remoteproc found, qrtr_smd never loaded, the
# auto-booting modem fell into the DOG stalled-init crash storm and
# the ADSP booted without QRTR - no apr_audio_svc, no soundcard, no
# wifi pinctrl supplier, no modem in ModemManager), then stops the
# modem if it auto-booted (ends any storm, protects the EFS age pair),
# loads qrtr-smd in the safe offline window and starts it;
# luma-uim-select and ModemManager follow with retry drop-ins (nura
# parity) and the SSC sensors server starts after the bring-up with
# the hexagonrpc layout rebuilt on the tmpfs. luma-qrtr-smd.service
# loads qrtr_smd at sysinit Before luma-adsp-start: the ADSP opens
# apr_audio_svc exactly once at handover and never retries, so it
# must never boot without QRTR.
# The greeter is gated on the sensors being reachable, so mutter computes
# panel-orientation-managed with the accelerometer already discovered.
# Source0 is reatoll-platform.tar, assembled at build time from the
# committed src/luma-reatoll-platform/root tree by
# scripts/mobile/build-reatoll-platform.sh (scripts, units, drop-ins and
# configs, MIT-licensed, from postmarketOS); no archive is committed,
# docs/devices.md keeps src/ source-only. The
# reatoll bring-up modprobe blacklist keeps qrtr_smd out (glink smem
# tx crash: alias autoload stays blocked, the boot chain loads it by
# hand once the modem and CDSP are stopped). The camera stack is now
# brought up at boot: the luma-camera-bringup service powers titan_top,
# binds the CCI and camss drivers and modprobes the sensor modules (the
# fixed qcom-camss module ships in the kernel-modules kit), and the
# libcamera simple IPA tuning files for the six sensors ship under
# /etc. The ADSP remoteproc auto-recovery is disabled (s2idle survival
# workaround).
# The GNSS stack follows the nura recipe: gnssmon (nura gnssmon-v9,
# unchanged) streams NMEA from the ADSP LOC QRTR service, qraw (the
# lost nura tool re-derived from its wrapper call pattern) unlocks the
# GNSS engine via QMI_LOC SET_ENGINE_LOCKED, nmea-sock replaces socat
# and serves the stream on /var/run/gps-nmea.sock, and the geoclue
# network-nmea drop-in feeds the location framework.
# The WCN3990 Bluetooth controller comes up HCI_UNCONFIGURED with the
# distro NVM template (zero BD address, invisible to bluez): the
# luma-bt-addr service sets a runtime locally administered unicast address before bluetoothd
# starts, timeout-hardened so it can never block the boot.
# The call-audio chain (M6): q6voiced watches the ModemManager DBus call
# state and routes the VoiceMMode1 FE (hw:0,2) through luma-call-audio.sh
# (NAME-based mixer recipes); q6voice-modules.service loads the q6voice
# port modules (kernel-modules kit reattoll1.10) at sysinit with the
# q6afe boot-race wait, and luma-audio-amp.service loads the tfa9874
# speaker amplifier module.
# GUI audio round 4 (kit 0.6.9-4): the UCM Receiver device is mono (the
# sm8250-style BE fixup forces RX_CODEC_DMA_RX_0 to 1ch; a 2ch UCM device
# made ACP open the FE stereo and the earpiece played static), and the
# greeter session keeps its portal grants: the 90-luma-greeter-data-home
# user environment generator points XDG_DATA_HOME at the persistent seat
# data dir (Luma leaves it unset, defaulting to the tmpfs greeter HOME, so
# the xdg-permission-store database was wiped every reboot), the
# luma-reatoll-greeter-data tmpfiles rule creates the dir, and the
# luma-app-permissions person-session mask (etc drop-in symlinked to
# /dev/null, Luma documented escape hatch) lets the permission dialog
# service run in the greeter session so apps can ask for the microphone.
# Haptics are a native feedbackd device theme (realme,reatoll.json, name
# $device) merged over default through the kernel compatible; there is no
# custom named-theme dconf default and no feedbackd lookup patch.
%global debug_package %{nil}
%global dist .fc44^staging.beta2.20261226.05

Name:           luma-reatoll-platform
Version:        0.7.1
Release:        15.luma.1%{?dist}
Summary:        Realme 6 Pro platform services for Luma
License:        MIT AND Apache-2.0
URL:            https://github.com/SimplyLuma/luma
Source0:        reatoll-platform.tar
Source1:        reatoll-display-geometry.json
# BuildArch: noarch dropped: the kit still ships aarch64 ELF binaries (rpm 6 hard-fails ELF in noarch)
BuildRequires:  dbus-devel
BuildRequires:  diffutils
BuildRequires:  gcc
BuildRequires:  make
BuildRequires:  pkgconf-pkg-config
BuildRequires:  python3
BuildRequires:  systemd-rpm-macros
Requires:       alsa-utils
Requires:       bash
Requires:       bluez
Requires:       dconf
Requires:       device-mapper-libs
Requires:       feedbackd
Requires:       findutils
Requires:       geoclue2
Requires:       gawk
Requires:       grep
Requires:       hexagonrpcd
Requires:       kmod
Requires:       make-dynpart-mappings
Requires:       prairie-icon-theme
Requires:       python3
Requires:       qrtr
Requires:       rmtfs
Requires:       rmtfs-reatoll
Requires:       systemd
Requires:       kernel-modules-luma-reatoll
Requires:       qcom-efsd
Requires:       tqftpserv
Requires:       util-linux

%description
Realme 6 Pro platform services on the shared Luma ARM image: the
postmarketOS msm-firmware-loader with the dynamic-partition mappings,
the enablement of rmtfs, tqftpserv and the hexagonrpcd FastRPC
servers for the ADSP, and the deterministic modem bring-up chain
(crash-window wait, qrtr-smd, UIM provisioning, ModemManager retries)
and the SSC sensors chain (hexagonrpc layout, sensors protection
domain server, self-healing iio-sensor-proxy). The GNSS stack brings the ADSP LOC
service online the nura way (gnssmon NMEA stream, qraw engine unlock,
nmea-sock unix socket) and feeds geoclue network-nmea. The camera stack comes
up at boot: the camera bring-up service powers the camera island,
binds the CCI and camss drivers and modprobes the sensor modules, and
the libcamera simple IPA tuning files for the six sensors ship under
/etc. The ADSP remoteproc auto-recovery is disabled to survive
suspend. The WCN3990 Bluetooth controller comes up HCI_UNCONFIGURED
with the distro NVM template (zero BD address, invisible to bluez):
the luma-bt-addr service sets a runtime locally administered unicast address before bluetoothd
starts, timeout-hardened so it can never block the boot. The call-audio
chain opens the VoiceMMode1 FE on ModemManager call state with the
verified earpiece and mic mixer recipes, loading the q6voice port
modules and the tfa9874 amplifier at boot. Installed from the Realme 6
Pro device repository as a client-side layer.

# Prairie is the sole unlocked system default: it carries the lumaui-*
# symbolic set the shell draws, which Adwaita does not carry; without it a Luma
# symbolic icon renders as image-missing, which is how the Torch quick toggle
# showed a white square. %post rebuilds the dconf system database: a file in
# luma.d/ is only a source file until then.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f root/usr/sbin/msm-firmware-loader.sh
test -f root/usr/share/feedbackd/themes/realme,reatoll.json
test ! -e root/usr/share/feedbackd/themes/luma.json
test ! -e root/etc/dconf/db/luma.d/02-luma-feedbackd
test -f root/etc/dconf/db/luma.d/03-luma-icons
grep -qF '"name" : "$device"' root/usr/share/feedbackd/themes/realme,reatoll.json
grep -qF '"parent-name" : "default"' root/usr/share/feedbackd/themes/realme,reatoll.json

%build
# No -ffile-prefix-map/-fdebug-prefix-map here: a relative comp_dir cannot
# be anchored by debugedit, which silently empties the debugsource
# package (all builds below are single-command cc invocations).
# debugedit already rewrites DWARF paths relative to the build base,
# so shipped debuginfo stays build-path independent.
export CFLAGS="%{build_cflags} -frandom-seed=luma-reatoll-platform-%{version}-%{release}"
srcdir=root/usr/share/device-realme-reatoll
# Vendored tinyalsa (BSD-3-Clause, see the LICENSE in the tree): static lib.
make -C $srcdir/q6voiced/tinyalsa/src CFLAGS="$CFLAGS" libtinyalsa.a
# GNSS tools: pure libc.
for t in gnssmon qraw nmea-sock; do
  cc $CFLAGS -o $t $srcdir/gnss/$t.c
done
# q6voiced: libdbus for the call-audio D-Bus watch + the vendored tinyalsa.
q6dir=$srcdir/q6voiced
cc $CFLAGS -I$q6dir/tinyalsa/include -o q6voiced $(pkg-config --cflags dbus-1) \
  $q6dir/q6voiced.c $q6dir/tinyalsa/src/libtinyalsa.a $(pkg-config --libs dbus-1)

%install
cp -a root/. %{buildroot}/
install -D -m 0644 %{SOURCE1} %{buildroot}/usr/share/luma/display-geometry.json
# Explicit /usr/sbin: the platform tree and %files use the legacy alias
# paths (they resolve through the usr-merge symlink on the target).
install -m 0755 gnssmon qraw nmea-sock q6voiced %{buildroot}/usr/sbin/
# Enabled by the package itself: a preset applies only on first install,
# and the rmtfs, tqftpserv and hexagonrpcd units come from other
# packages.
install -d %{buildroot}%{_unitdir}/multi-user.target.wants %{buildroot}%{_unitdir}/sysinit.target.wants
for unit in rmtfs tqftpserv hexagonrpcd-adsp-rootpd hexagonrpcd-ssc hexagonrpcd-sdsp msm-firmware-loader-unpack luma-camera-bringup luma-modem-bringup qcom-gps luma-bt-addr luma-boot-logger q6voiced luma-audio-amp luma-diag-router luma-efsd; do
  ln -s ../$unit.service %{buildroot}%{_unitdir}/multi-user.target.wants/$unit.service
done
ln -s ../msm-firmware-loader.service %{buildroot}%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
ln -s ../q6voice-modules.service %{buildroot}%{_unitdir}/sysinit.target.wants/q6voice-modules.service
ln -s ../luma-qrtr-smd.service %{buildroot}%{_unitdir}/sysinit.target.wants/luma-qrtr-smd.service
ln -s ../luma-mobile-profile.service %{buildroot}%{_unitdir}/sysinit.target.wants/luma-mobile-profile.service
# sysinit, not multi-user: the ADSP recovery flag has to be in place before
# luma-adsp-start writes "start" to the remoteproc (and After=multi-user.target
# next to WantedBy=multi-user.target was an ordering cycle).
ln -s ../rproc-adsp-recovery-off.service %{buildroot}%{_unitdir}/sysinit.target.wants/rproc-adsp-recovery-off.service
install -d %{buildroot}%{_unitdir}/graphical.target.wants %{buildroot}%{_unitdir}/timers.target.wants
ln -s ../luma-greeter-data-dir.service %{buildroot}%{_unitdir}/graphical.target.wants/luma-greeter-data-dir.service
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod u+rw,go-w,go+rX {} +
# The run-time profile generator must be executable; the profile it writes
# at run time is 0600 (NM refuses keyfile profiles readable by group/others).
chmod 0755 %{buildroot}/usr/sbin/luma-mobile-profile

%check
# rpm does not errexit build sections: without set -e a failing
# mid-script pin was silently swallowed (proof: 0.6.2..0.6.17-2 shipped
# with the bootguard comment tripping its own remoteproc[0-9] pin).
# Negative pins must use the if/exit form: the shell ! exemption keeps
# bare "! grep" from ever failing the build even under set -e.
set -e
# The Shell reads this exact canonical profile; pin its identity and
# Davide-approved Nura geometry and file mode at the RPM boundary. Target
# Realme four-rotation qualification remains a separate hardware gate.
cmp -s %{SOURCE1} %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '"schema": 1' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '"connector": "DSI-1"' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '"nativeWidth": 1080' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '"nativeHeight": 2400' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '"provenance": "APPROVED VALUES; TARGET QUALIFICATION PENDING.' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF 'Nura' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '{"x": 0, "y": 0, "width": 253, "height": 108}' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '{"x": 987, "y": 0, "width": 93, "height": 93}' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '{"x": 0, "y": 2307, "width": 93, "height": 93}' %{buildroot}/usr/share/luma/display-geometry.json
grep -qF '{"x": 987, "y": 2307, "width": 93, "height": 93}' %{buildroot}/usr/share/luma/display-geometry.json
test "$(stat -c '%a' %{buildroot}/usr/share/luma/display-geometry.json)" = 644
# Haptics use feedbackd's native device-theme lookup: the kernel's
# realme,reatoll compatible selects this file and merges its tuned quiet
# profile over stock default. No named-theme dconf default or feedbackd patch.
test -f %{buildroot}/usr/share/feedbackd/themes/realme,reatoll.json
test ! -e %{buildroot}/usr/share/feedbackd/themes/luma.json
test ! -e %{buildroot}/etc/dconf/db/luma.d/02-luma-feedbackd
test -f %{buildroot}/etc/dconf/db/luma.d/03-luma-icons
grep -qF '"name" : "$device"' %{buildroot}/usr/share/feedbackd/themes/realme,reatoll.json
grep -qF '"parent-name" : "default"' %{buildroot}/usr/share/feedbackd/themes/realme,reatoll.json
grep -qF '"event-name" : "button-pressed", "duration" : 100, "magnitude" : 1.0, "count" : 1' %{buildroot}/usr/share/feedbackd/themes/realme,reatoll.json
grep -q "icon-theme=.Prairie." %{buildroot}/etc/dconf/db/luma.d/03-luma-icons
test -x %{buildroot}/usr/sbin/msm-firmware-loader.sh
test -f %{buildroot}%{_unitdir}/fprintd.service.d/10-luma-no-idle-exit.conf
test -f %{buildroot}%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
test -f %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
grep -q '^ExecStart=$' %{buildroot}%{_unitdir}/fprintd.service.d/10-luma-no-idle-exit.conf
grep -q '^ExecStart=/usr/libexec/fprintd --no-timeout$' %{buildroot}%{_unitdir}/fprintd.service.d/10-luma-no-idle-exit.conf
grep -q '^Environment=GQ_FAST_WARM=0$' %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
grep -q '^Environment=GQ_GF_REOPEN=2$' %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
grep -q '^Environment=GQ_STUDY_ENROLL=0$' %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
grep -q '^Environment=GQ_STUDY_MATCH=0$' %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
grep -q '^Environment=GQ_STUDY_FAIL=0$' %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
grep -q '^Environment=GQ_STITCH=0$' %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
grep -q '^Environment=GQ_LIVENESS=0$' %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
grep -q '^Environment=GQ_STUDY_1079=0$' %{buildroot}%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
test -x %{buildroot}/usr/sbin/luma-reatoll-migrate-stale
# A payload path must never be selected for deletion by the migration.
migration_dry_run=$(mktemp)
%{buildroot}/usr/sbin/luma-reatoll-migrate-stale --root %{buildroot} --dry-run >"$migration_dry_run"
if grep -q '^would back up and remove /' "$migration_dry_run"; then
  printf 'platform migration allow-list overlaps the RPM payload\n' >&2
  cat "$migration_dry_run" >&2
  rm -f "$migration_dry_run"
  exit 1
fi
rm -f "$migration_dry_run"
# First-boot oneshot: unit file, extended helper, preset and wants symlink.
test -f %{buildroot}%{_unitdir}/luma-reatoll-etc-cleanup.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-reatoll-etc-cleanup.service
test "$(readlink %{buildroot}%{_unitdir}/multi-user.target.wants/luma-reatoll-etc-cleanup.service)" = ../luma-reatoll-etc-cleanup.service
test -f %{buildroot}/usr/lib/systemd/system-preset/90-luma-reatoll.preset
grep -q '^enable luma-reatoll-etc-cleanup.service$' %{buildroot}/usr/lib/systemd/system-preset/90-luma-reatoll.preset
test -x %{buildroot}/usr/sbin/luma-reatoll-etc-cleanup-extended
# The oneshot unit must reference all three cleanup helpers and the state stamp.
# (systemd-analyze verify is not used here: against a buildroot it cannot
# resolve system binaries like /usr/bin/touch, so it always fails outside a
# booted system. The grep pins below verify the unit content directly.)
grep -q 'ExecStart=/usr/sbin/luma-reatoll-migrate-stale --root /' %{buildroot}%{_unitdir}/luma-reatoll-etc-cleanup.service
grep -q 'luma-rmtfs-migrate-stale --root /' %{buildroot}%{_unitdir}/luma-reatoll-etc-cleanup.service
grep -q 'ExecStart=/usr/sbin/luma-reatoll-etc-cleanup-extended --root /' %{buildroot}%{_unitdir}/luma-reatoll-etc-cleanup.service
grep -q 'ConditionPathExists=!/var/lib/luma-reatoll-etc-cleanup/.done' %{buildroot}%{_unitdir}/luma-reatoll-etc-cleanup.service
grep -q 'StateDirectory=luma-reatoll-etc-cleanup' %{buildroot}%{_unitdir}/luma-reatoll-etc-cleanup.service
# The extended helper must select no payload path.
extended_dry_run=$(mktemp)
%{buildroot}/usr/sbin/luma-reatoll-etc-cleanup-extended --root %{buildroot} --dry-run >"$extended_dry_run"
if grep -q '^would back up and remove /' "$extended_dry_run"; then
  printf 'extended cleanup allow-list overlaps the RPM payload\n' >&2
  cat "$extended_dry_run" >&2
  rm -f "$extended_dry_run"
  exit 1
fi
rm -f "$extended_dry_run"
# RO-/var safety: the post-install scriptlet must not invoke any migration
# helper or write to /var. rpm-ostree mounts /var read-only in the scriptlet
# sandbox (Errno 30). Comment lines (starting with #) are excluded.
# The section tag is built dynamically so the literal string does not appear
# in this %check section (device tests split the spec on it).
spec_file=%{SPECFILE}
if [ -n "$spec_file" ] && [ -f "$spec_file" ]; then
  pct=%
  post_tag="${pct}post"
  post_body=$(awk -v tag="$post_tag" '$0 == tag {flag=1;next} /^%%[a-z]/{if(flag)flag=0} flag' "$spec_file")
  post_code=$(printf '%s' "$post_body" | grep -v '^#')
  for helper in luma-reatoll-migrate-stale luma-rmtfs-migrate-stale luma-reatoll-etc-cleanup-extended; do
    if printf '%s' "$post_code" | grep -q "$helper"; then
      printf 'luma-reatoll-platform: post scriptlet must not invoke %s (RO-/var sandbox)\n' "$helper" >&2
      exit 1
    fi
  done
  if printf '%s' "$post_code" | grep -Eq '/var/(lib|tmp|cache)'; then
    printf 'luma-reatoll-platform: post scriptlet must not write to /var (RO-/var sandbox)\n' >&2
    exit 1
  fi
fi
test -f %{buildroot}%{_sysconfdir}/systemd/system.conf.d/30-luma-runtime-watchdog.conf
if grep -q LogFilterPatterns %{buildroot}%{_unitdir}/qcom-gps.service; then exit 1; fi
grep -q '^RuntimeWatchdogSec=30s$' %{buildroot}%{_sysconfdir}/systemd/system.conf.d/30-luma-runtime-watchdog.conf
test -f %{buildroot}%{_sysconfdir}/systemd/journald.conf.d/50-luma-reatoll-journal-cap.conf
grep -q '^SystemMaxUse=512M$' %{buildroot}%{_sysconfdir}/systemd/journald.conf.d/50-luma-reatoll-journal-cap.conf
grep -q 'DeviceAllow=/dev/goodix_fp rw' %{buildroot}%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
grep -q 'DeviceAllow=/dev/teepriv0 rw' %{buildroot}%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
grep -q 'ReadWritePaths=/var/lib/goodixfp /var/lib/goodixfp-persist /var/lib/goodixfp-misc' %{buildroot}%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
test -f %{buildroot}/usr/lib/modules-load.d/reatoll-fingerprint.conf
grep -q '^goodix_fp_tee$' %{buildroot}/usr/lib/modules-load.d/reatoll-fingerprint.conf
test -f %{buildroot}/usr/lib/tmpfiles.d/reatoll-goodixfp.conf
grep -q '/var/lib/goodixfp ' %{buildroot}/usr/lib/tmpfiles.d/reatoll-goodixfp.conf
test ! -e %{buildroot}%{_unitdir}/pd-mapper.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
test -f %{buildroot}%{_unitdir}/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
test -f %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/hexagonrpcd-ssc.service
test ! -e %{buildroot}%{_unitdir}/multi-user.target.wants/pd-mapper.service
test ! -e %{buildroot}%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-sensorspd.service
grep -q 'After=.*luma-modem-bringup.service' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
if grep -q 'modprobe' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service; then exit 1; fi
if grep -q 'remoteproc-quiet' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service; then exit 1; fi
grep -q 'luma-ssc-layout.sh' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
grep -q 'ExecStart=/usr/bin/hexagonrpcd' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
# D2: ADSP root-PD and SSC use the non-secure node; SDSP is unchanged.
# Pin the packaged payload, not only the source-tree regression test.
rootpd=%{buildroot}%{_unitdir}/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
sdsp=%{buildroot}%{_unitdir}/hexagonrpcd-sdsp.service.d/10-msm-firmware-loader.conf
grep -qF 'ExecStart=/usr/bin/hexagonrpcd -f /dev/fastrpc-adsp -d adsp -R /run/msm-firmware-loader/hexagonrpc' "$rootpd"
grep -qF 'ExecStart=/usr/bin/hexagonrpcd -f /dev/fastrpc-adsp -d adsp -s -R /run/msm-firmware-loader/hexagonrpc' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
grep -qF 'ExecStart=/usr/bin/hexagonrpcd -f /dev/fastrpc-sdsp -d sdsp -s -R /run/msm-firmware-loader/hexagonrpc' "$sdsp"
if grep -qF '/dev/fastrpc-adsp-secure' "$rootpd" %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service; then exit 1; fi
if grep -qE 'Requires=.*\.mount|After=.*\.mount' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service; then exit 1; fi
test -x %{buildroot}/usr/sbin/luma-ssc-layout.sh
test -f %{buildroot}/usr/libexec/luma-fwpart.sh
# P4: loader and layout share one slot/mount resolver, and neither builds a
# per-partition path by hand (that is how the suffixed and unsuffixed
# spellings drifted apart).
grep -q 'luma_ab_get_slot' %{buildroot}/usr/libexec/luma-fwpart.sh
grep -q '^\. /usr/libexec/luma-fwpart\.sh$' %{buildroot}/usr/sbin/msm-firmware-loader.sh
grep -q '^\. /usr/libexec/luma-fwpart\.sh$' %{buildroot}/usr/sbin/luma-ssc-layout.sh
grep -q 'luma_fwpart vendor' %{buildroot}/usr/sbin/msm-firmware-loader.sh
grep -q 'luma_fwpart vendor' %{buildroot}/usr/sbin/luma-ssc-layout.sh
grep -q 'luma_fwpart dsp' %{buildroot}/usr/sbin/luma-ssc-layout.sh
grep -q 'luma_persist_path' %{buildroot}/usr/sbin/luma-ssc-layout.sh
grep -q 'luma_persist_path' %{buildroot}/usr/libexec/luma-fwpart.sh
if grep -qE 'MNT/(vendor|dsp)' %{buildroot}/usr/sbin/luma-ssc-layout.sh; then exit 1; fi
if grep -qF 'mnt/vendor$(' %{buildroot}/usr/sbin/msm-firmware-loader.sh; then exit 1; fi
if grep -qF 'mnt/dsp$(' %{buildroot}/usr/sbin/msm-firmware-loader.sh; then exit 1; fi
test -x %{buildroot}/usr/sbin/luma-audio-bootguard.sh
grep -q 'adsp' %{buildroot}/usr/sbin/luma-audio-bootguard.sh
grep -q 'modprobe qrtr_smd' %{buildroot}/usr/sbin/luma-audio-bootguard.sh
if grep -qE '^[^#]*remoteproc[0-9]' %{buildroot}/usr/sbin/luma-audio-bootguard.sh; then exit 1; fi
test -f %{buildroot}%{_unitdir}/luma-audio-bootguard.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-audio-bootguard.service

test -x %{buildroot}/usr/sbin/luma-uim-select.sh
grep -q change-provisioning-session %{buildroot}/usr/sbin/luma-uim-select.sh
test -f %{buildroot}%{_unitdir}/luma-uim-select.service
grep -q Before=ModemManager.service %{buildroot}%{_unitdir}/luma-uim-select.service
grep -q 'After=.*luma-modem-bringup.service' %{buildroot}%{_unitdir}/luma-uim-select.service
grep -q 'Requires=luma-modem-bringup.service' %{buildroot}%{_unitdir}/luma-uim-select.service
grep -q 'Restart=on-failure' %{buildroot}%{_unitdir}/luma-uim-select.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-uim-select.service
# H4/QRTR hardware gate: shipped for manual post-flash use only.
test -x %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
grep -q 'failed to send del client cmd' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
grep -q 'qrtr_local_enqueue' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
grep -q 'NRestarts' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
grep -q -- '-:gate/qstate' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
# H1: every prerequisite/setup/trace failure is a hard FAIL, never SKIP.
grep -q 'luma-diag-router.service' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
grep -q 'required unit is not active' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
grep -q 'missing or non-numeric' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
grep -q 'G2 trace contains no gate:qstate events' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
grep -q 'G2 synthetic socket trigger/setup failed' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh
if grep -q 'G2 SKIP' %{buildroot}/usr/sbin/luma-qrtr-hw-gate.sh; then
  printf 'luma-qrtr-hw-gate must not skip tracing failures\n' >&2
  exit 1
fi
# The gate is manual: no unit may reference it (negative pin, if/exit form).
if grep -rq 'luma-qrtr-hw-gate' %{buildroot}%{_unitdir}/; then
  printf 'luma-qrtr-hw-gate must not be referenced by any systemd unit\n' >&2
  exit 1
fi

# luma-modem-bringup: deterministic qrtr-smd load, v4 race fix (session 57)
test -x %{buildroot}/usr/sbin/luma-modem-bringup.sh
grep -q 'modem-bringup v4' %{buildroot}/usr/sbin/luma-modem-bringup.sh
grep -q 'registration wait' %{buildroot}/usr/sbin/luma-modem-bringup.sh
grep -q 'no modem remoteproc after 60s' %{buildroot}/usr/sbin/luma-modem-bringup.sh
grep -q 'offline' %{buildroot}/usr/sbin/luma-modem-bringup.sh
grep -q 'modprobe qrtr_smd' %{buildroot}/usr/sbin/luma-modem-bringup.sh
# luma-qrtr-smd: qrtr_smd before the ADSP handover (session 57)
test -f %{buildroot}%{_unitdir}/luma-qrtr-smd.service
grep -q 'ExecStart=/usr/sbin/modprobe qrtr_smd' %{buildroot}%{_unitdir}/luma-qrtr-smd.service
grep -q 'Before=luma-adsp-start.service' %{buildroot}%{_unitdir}/luma-qrtr-smd.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/luma-qrtr-smd.service
grep -q 'luma-qrtr-smd.service' %{buildroot}%{_unitdir}/luma-adsp-start.service
test -f %{buildroot}%{_unitdir}/luma-modem-bringup.service
grep -q 'Before=luma-uim-select.service' %{buildroot}%{_unitdir}/luma-modem-bringup.service
grep -q 'After=.*msm-firmware-loader' %{buildroot}%{_unitdir}/luma-modem-bringup.service
grep -q 'ModemManager.service' %{buildroot}%{_unitdir}/luma-modem-bringup.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-modem-bringup.service
test -f %{buildroot}%{_unitdir}/ModemManager.service.d/10-retry.conf
grep -q 'Restart=on-failure' %{buildroot}%{_unitdir}/ModemManager.service.d/10-retry.conf
# rmtfs-reatoll (binary + rmtfs.service drop-in) moved to its own
# source-built package: upstream rmtfs 1.3 + patches/rmtfs/reatoll/.
test ! -e %{buildroot}/usr/sbin/rmtfs-reatoll
test ! -e %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf

# DIAG stack: the binaries ship from the source-built diag and qcom-efsd
# packages (Requires above); the units stay here.
test ! -e %{buildroot}/usr/sbin/diag-router
test ! -e %{buildroot}/usr/sbin/qcom-efsd
test ! -e %{buildroot}/usr/sbin/send_data
test -f %{buildroot}%{_unitdir}/luma-diag-router.service
grep -q 'ExecStart=/usr/sbin/diag-router' %{buildroot}%{_unitdir}/luma-diag-router.service
grep -q 'After=.*luma-modem-bringup.service' %{buildroot}%{_unitdir}/luma-diag-router.service
grep -q 'Restart=on-failure' %{buildroot}%{_unitdir}/luma-diag-router.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-diag-router.service
test -f %{buildroot}%{_unitdir}/luma-efsd.service
grep -q 'ExecStart=/usr/sbin/qcom-efsd -uid 0' %{buildroot}%{_unitdir}/luma-efsd.service
grep -q 'Wants=luma-diag-router.service' %{buildroot}%{_unitdir}/luma-efsd.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-efsd.service
# pas-module orders after rmtfs (was a live-only drop-in)
test -f %{buildroot}%{_unitdir}/luma-pas-module.service.d/30-after-rmtfs.conf
grep -q 'After=rmtfs.service' %{buildroot}%{_unitdir}/luma-pas-module.service.d/30-after-rmtfs.conf
# Mobile data: NO committed NetworkManager connection (docs/devices.md:
# profiles are created from the SIM at run time). The generator ships
# instead and writes the profile only when none exists. No apn= key
# (ModemManager auto-APN picks the operator APN from the inserted SIM),
# no sim-id= (any SIM may activate it). Privacy/cost policy (Dec 2026
# security review): home-only=true (no roaming attach) and
# autoconnect=false (no automatic data attach; user activates explicitly).
# autoconnect-priority=-100 keeps wifi preferred when both are up.
if find %{buildroot} -name '*.nmconnection' | grep -q .; then exit 1; fi
test -x %{buildroot}/usr/sbin/luma-mobile-profile
test -f %{buildroot}%{_unitdir}/luma-mobile-profile.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/luma-mobile-profile.service
grep -q 'autoconnect=false' %{buildroot}/usr/sbin/luma-mobile-profile
grep -q 'autoconnect-priority=-100' %{buildroot}/usr/sbin/luma-mobile-profile
grep -q 'home-only=true' %{buildroot}/usr/sbin/luma-mobile-profile
if grep -qE '^(apn|sim-id)=' %{buildroot}/usr/sbin/luma-mobile-profile; then exit 1; fi
# Functional: run the generator against a scratch dir (env override),
# verify the profile it writes, then verify a user edit survives a rerun.
t=$(mktemp -d)
LUMA_MOBILE_PROFILE=$t/luma-mobile.nmconnection %{buildroot}/usr/sbin/luma-mobile-profile
grep -q 'type=gsm' $t/luma-mobile.nmconnection
grep -q 'autoconnect=false' $t/luma-mobile.nmconnection
grep -q 'autoconnect-priority=-100' $t/luma-mobile.nmconnection
grep -q 'home-only=true' $t/luma-mobile.nmconnection
if grep -qE '^(apn|sim-id)=' $t/luma-mobile.nmconnection; then exit 1; fi
test "$(stat -c %a $t/luma-mobile.nmconnection)" = 600
echo '# user edit' >> $t/luma-mobile.nmconnection
LUMA_MOBILE_PROFILE=$t/luma-mobile.nmconnection %{buildroot}/usr/sbin/luma-mobile-profile
grep -q 'user edit' $t/luma-mobile.nmconnection
rm -rf $t

# luma-adsp-start: deferred ADSP boot (M2 apr_audio_svc race fix)

test -x %{buildroot}/usr/sbin/luma-adsp-start.sh
grep -q no-auto-boot %{buildroot}/usr/sbin/luma-adsp-start.sh
test -f %{buildroot}%{_unitdir}/luma-adsp-start.service
grep -q After=msm-firmware-loader.service %{buildroot}%{_unitdir}/luma-adsp-start.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/luma-adsp-start.service
# luma-pas-module: patched qcom_q6v5_pas loader (M2). The patched module
# ships in kernel-modules-luma-reatoll (Requires above); the platform no
# longer carries a prebuilt .ko.
test ! -e %{buildroot}/etc/luma-modules/qcom_q6v5_pas.ko
test -x %{buildroot}/usr/sbin/luma-pas-module.sh
grep -q 'modprobe qcom_q6v5_pas' %{buildroot}/usr/sbin/luma-pas-module.sh
if grep -q 'insmod' %{buildroot}/usr/sbin/luma-pas-module.sh; then exit 1; fi
grep -q 'blacklist qcom_q6v5_pas' %{buildroot}/usr/lib/modprobe.d/luma-pas-blacklist.conf
test -f %{buildroot}%{_unitdir}/luma-pas-module.service
grep -q Before=luma-adsp-start.service %{buildroot}%{_unitdir}/luma-pas-module.service
grep -q luma-pas-module.service %{buildroot}%{_unitdir}/luma-adsp-start.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/luma-pas-module.service

test -f %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
grep -q 'Restart=always' %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
# kit 0.6.17: sensor readiness gate (sns_registry race), ssc ordering untouched
test -f %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/60-reatoll-sensor-ready.conf
grep -q 'ExecStartPost=/usr/sbin/luma-sensor-ready-check.sh' %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/60-reatoll-sensor-ready.conf
grep -q 'StartLimitBurst=20' %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/60-reatoll-sensor-ready.conf
test -x %{buildroot}/usr/sbin/luma-sensor-ready-check.sh
grep -q 'net.hadess.SensorProxy' %{buildroot}/usr/sbin/luma-sensor-ready-check.sh
if grep -qE '^[^#]*SECONDS' %{buildroot}/usr/sbin/luma-sensor-ready-check.sh; then exit 1; fi
# 0.6.17-2 regression pin: escaping leaks put literal backslash-quotes in the
# shipped script, so the gate grep never matched and the unit cycled into the
# start limit. No backslash may appear in the script; the working pattern pinned.
if grep -q '\\' %{buildroot}/usr/sbin/luma-sensor-ready-check.sh; then exit 1; fi
grep -q 'grep -q "true"' %{buildroot}/usr/sbin/luma-sensor-ready-check.sh
# P2: the gate is the accelerometer, and the script says so instead of
# promising a "full sensor set" it does not check (light is not even enabled
# by 81-ssc-reatoll-sensors.rules, proximity is not what mutter needs).
grep -q 'HasAccelerometer and nothing else' %{buildroot}/usr/sbin/luma-sensor-ready-check.sh
# bootguard firing window law: hexagonrpcd-ssc must stay byte-identical
grep -q 'ExecStart=/usr/bin/hexagonrpcd' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
if grep -q 'After=.*luma-adsp-start' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service; then exit 1; fi
grep -q 'ssc-accel' %{buildroot}/usr/lib/udev/rules.d/81-ssc-reatoll-sensors.rules
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/reatoll-gpu-floor.service
test -f %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
test -L %{buildroot}/usr/share/alsa/ucm2/conf.d/sm8250/Realme-reatoll.conf
test "$(cat %{buildroot}/usr/share/device-realme-reatoll/socinfo/hw_platform)" = IDP
test "$(cat %{buildroot}/usr/share/device-realme-reatoll/socinfo/platform_subtype)" = charm
grep -q 'softdep qcom_q6v5_pas pre: oplus_sensor_devinfo' %{buildroot}/usr/lib/modprobe.d/reatoll-sensors.conf
test -f %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf
grep -q 'blacklist qrtr_smd' %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf
grep -q 'TX SMIC MUX1' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
grep -q 'MultiMedia2 Mixer TX_CODEC_DMA_TX_3' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
grep -q 'TERT_MI2S_RX Audio Mixer MultiMedia1' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
grep -q 'RX_CODEC_DMA_RX_0 Audio Mixer MultiMedia1' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
grep -q 'HPHL Switch' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
test -f %{buildroot}/usr/share/wireplumber/wireplumber.conf.d/41-luma-alsa-ucm.conf
grep -q 'api.alsa.use-acp = true' %{buildroot}/usr/share/wireplumber/wireplumber.conf.d/41-luma-alsa-ucm.conf
grep -q 'api.alsa.use-ucm = true' %{buildroot}/usr/share/wireplumber/wireplumber.conf.d/41-luma-alsa-ucm.conf
test -f %{buildroot}/usr/share/wireplumber/wireplumber.conf.d/42-luma-voice-fe.conf
grep -q 'node.disabled' %{buildroot}/usr/share/wireplumber/wireplumber.conf.d/42-luma-voice-fe.conf
# 0.6.9-4: Receiver mono (BE fixup forces RX_CODEC_DMA_RX_0 to 1ch)
grep -q 'PlaybackChannels 1' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
# 0.6.9-4: greeter persistent portal grants
test -x %{buildroot}/usr/lib/systemd/user-environment-generators/90-luma-greeter-data-home
grep -q 'XDG_DATA_HOME=/var/lib/gdm/seat0/data' %{buildroot}/usr/lib/systemd/user-environment-generators/90-luma-greeter-data-home
grep -q '/run/gdm/home/gdm-greeter' %{buildroot}/usr/lib/systemd/user-environment-generators/90-luma-greeter-data-home
# 0.6.9-5: the data dir is created by a service, not tmpfiles (gdm-greeter
# is a DynamicUser, unknown at early-boot tmpfiles time)
test -x %{buildroot}/usr/sbin/luma-greeter-data-dir.sh
grep -q 'getent passwd gdm-greeter' %{buildroot}/usr/sbin/luma-greeter-data-dir.sh
test -f %{buildroot}%{_unitdir}/luma-greeter-data-dir.service
test -L %{buildroot}%{_unitdir}/graphical.target.wants/luma-greeter-data-dir.service
test -L %{buildroot}%{_sysconfdir}/systemd/user/luma-app-permissions.service.d/10-luma-person-session.conf
# 0.6.9-5: mic DEC digital gain +24dB (TX_DEC0/1 Volume 108, driver default 84=0dB)
grep -q "name='TX_DEC0 Volume' 108" %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
grep -q "name='TX_DEC1 Volume' 108" %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
test $(grep -c '^SectionDevice' %{buildroot}/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf) = 3
test -x %{buildroot}/usr/sbin/luma-ssc-sensor-ready.sh
grep -q 'b true' %{buildroot}/usr/sbin/luma-ssc-sensor-ready.sh
test -f %{buildroot}%{_unitdir}/luma-ssc-sensor-ready.service
grep -q 'Requires=iio-sensor-proxy.service' %{buildroot}%{_unitdir}/luma-ssc-sensor-ready.service
test -f %{buildroot}%{_unitdir}/gdm.service.d/50-reatoll-sensors.conf
grep -q 'luma-ssc-sensor-ready.service' %{buildroot}%{_unitdir}/gdm.service.d/50-reatoll-sensors.conf
# P3: the greeter gate fails open on purpose and the gdm drop-in only Wants
# it. A Requires= here plus an exit 1 in the script would turn a dead SSC
# stack into a phone with no greeter at all.
grep -q 'FAILS OPEN' %{buildroot}/usr/sbin/luma-ssc-sensor-ready.sh
grep -q 'fail-open by design' %{buildroot}/usr/sbin/luma-ssc-sensor-ready.sh
grep -q '^Wants=luma-ssc-sensor-ready.service$' %{buildroot}%{_unitdir}/gdm.service.d/50-reatoll-sensors.conf
if grep -q '^Requires=luma-ssc-sensor-ready.service$' %{buildroot}%{_unitdir}/gdm.service.d/50-reatoll-sensors.conf; then exit 1; fi
grep -q '0, 0, 1' %{buildroot}/usr/lib/udev/rules.d/81-libssc-realme-reatoll.rules
test -f %{buildroot}%{_sysconfdir}/systemd/system/sshd.service.d/10-luma-restorecon.conf
grep -q 'restorecon -R /var/roothome/.ssh' %{buildroot}%{_sysconfdir}/systemd/system/sshd.service.d/10-luma-restorecon.conf

test -x %{buildroot}/usr/sbin/luma-camera-bringup.sh
grep -q 'bu64253 qcom-camss' %{buildroot}/usr/sbin/luma-camera-bringup.sh
if grep -q 'insmod' %{buildroot}/usr/sbin/luma-camera-bringup.sh; then exit 1; fi
grep -q 'power/control' %{buildroot}/usr/sbin/luma-camera-bringup.sh
test -f %{buildroot}%{_unitdir}/luma-camera-bringup.service
grep -q 'ExecStart=/usr/sbin/luma-camera-bringup.sh' %{buildroot}%{_unitdir}/luma-camera-bringup.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-camera-bringup.service
test -f %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
grep -qF 'cat "$$r/name"' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
grep -qF 'echo disabled > "$$r/recovery"' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
if grep -qE '^[^#]*remoteproc[0-9]' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service; then exit 1; fi
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/rproc-adsp-recovery-off.service
# P1: the unit is pulled by sysinit and ordered against luma-adsp-start, never
# against the target that pulls it in (After=multi-user.target next to
# WantedBy=multi-user.target is the ordering cycle this pin keeps out).
test ! -e %{buildroot}%{_unitdir}/multi-user.target.wants/rproc-adsp-recovery-off.service
if grep -qE '^[^#]*After=multi-user\.target' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service; then exit 1; fi
grep -q '^WantedBy=sysinit.target$' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
grep -q '^Before=luma-adsp-start.service$' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
grep -q '^After=luma-pas-module.service$' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
grep -q '^Requires=luma-pas-module.service$' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
if grep -q 'blacklist qcom_camss' %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf; then exit 1; fi
if grep -q 'blacklist s5kjn1' %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf; then exit 1; fi
for f in imx471 gc8054 s5kgw1 s5k3m5 gc2375h hi846; do
  test -f %{buildroot}/etc/libcamera/ipa/simple/$f.yaml
done
grep -q 'blackLevel' %{buildroot}/etc/libcamera/ipa/simple/imx471.yaml
grep -q 'ccms' %{buildroot}/etc/libcamera/ipa/simple/s5kgw1.yaml

# GNSS (session 54): ADSP LOC via QRTR, nura-parity chain
test -x %{buildroot}/usr/sbin/gnssmon
if grep -q "pos report status" %{buildroot}/usr/share/device-realme-reatoll/gnss/gnssmon.c; then exit 1; fi
grep -q "nmea silence, restarting" %{buildroot}/usr/share/device-realme-reatoll/gnss/gnssmon.c
test -x %{buildroot}/usr/sbin/qraw
test -x %{buildroot}/usr/sbin/nmea-sock
test -x %{buildroot}/usr/sbin/luma-gps.sh
grep -q 'qrtr-lookup' %{buildroot}/usr/sbin/luma-gps.sh
grep -q '01040001000000' %{buildroot}/usr/sbin/luma-gps.sh
grep -q 'gps-nmea.sock' %{buildroot}/usr/sbin/luma-gps.sh
test -f %{buildroot}%{_unitdir}/qcom-gps.service
grep -q 'ExecStart=/usr/sbin/luma-gps.sh' %{buildroot}%{_unitdir}/qcom-gps.service
grep -q 'Restart=always' %{buildroot}%{_unitdir}/qcom-gps.service
grep -q 'UMask=0000' %{buildroot}%{_unitdir}/qcom-gps.service
test -f %{buildroot}/etc/geoclue/conf.d/92-luma-maps.conf
grep -q 'allowed=true' %{buildroot}/etc/geoclue/conf.d/92-luma-maps.conf
grep -q '\[luma-maps\]' %{buildroot}/etc/geoclue/conf.d/92-luma-maps.conf
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/qcom-gps.service
test -f %{buildroot}%{_sysconfdir}/geoclue/conf.d/91-luma-gps.conf
grep -q 'nmea-socket=/var/run/gps-nmea.sock' %{buildroot}%{_sysconfdir}/geoclue/conf.d/91-luma-gps.conf
grep -q '\[luma-gps-test\]' %{buildroot}%{_sysconfdir}/geoclue/conf.d/91-luma-gps.conf
for f in gnssmon.c qraw.c nmea-sock.c; do
  test -f %{buildroot}/usr/share/device-realme-reatoll/gnss/$f
done
grep -q 'socket(42,SOCK_DGRAM,0)' %{buildroot}/usr/share/device-realme-reatoll/gnss/gnssmon.c

# BT: runtime-local address, no shipped identifier and no silent no-op
test -x %{buildroot}/usr/sbin/luma-bt-addr.sh
grep -q 'timeout 5 "$BTMGMT" --index 0 public-addr "$addr"' %{buildroot}/usr/sbin/luma-bt-addr.sh
grep -q 'od -An -N6 -tu1 /dev/urandom' %{buildroot}/usr/sbin/luma-bt-addr.sh
grep -q 'first=$(( (first | 2) & 254 ))' %{buildroot}/usr/sbin/luma-bt-addr.sh
grep -q 'LUMA_BT_ADDR_STATE_DIR' %{buildroot}/usr/sbin/luma-bt-addr.sh
grep -q 'fail "btmgmt rejected the runtime-local address after 3 attempts"' %{buildroot}/usr/sbin/luma-bt-addr.sh
if grep -Eq 'public-addr[[:space:]]+([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}' %{buildroot}/usr/sbin/luma-bt-addr.sh; then exit 1; fi
if grep -q 'XX:XX:XX' %{buildroot}/usr/sbin/luma-bt-addr.sh; then exit 1; fi
test -f %{buildroot}%{_unitdir}/luma-bt-addr.service
grep -q 'ExecStart=/usr/sbin/luma-bt-addr.sh' %{buildroot}%{_unitdir}/luma-bt-addr.service
grep -q 'UMask=0077' %{buildroot}%{_unitdir}/luma-bt-addr.service
grep -q 'TimeoutStartSec=90' %{buildroot}%{_unitdir}/luma-bt-addr.service
grep -q 'Before=bluetooth.service' %{buildroot}%{_unitdir}/luma-bt-addr.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-bt-addr.service

# Boot logger: proven heredoc/systemd format, hardened and explicitly enabled
test -f %{buildroot}%{_unitdir}/luma-boot-logger.service
grep -qF "ExecStart=/bin/sh -c 'dmesg > /var/boot-dmesg-\$(date +" %{buildroot}%{_unitdir}/luma-boot-logger.service
grep -qF "journalctl --no-pager -b > /var/boot-journal-\$(date +" %{buildroot}%{_unitdir}/luma-boot-logger.service
grep -qF "systemctl list-units --failed --no-pager > /var/boot-failed-\$(date +" %{buildroot}%{_unitdir}/luma-boot-logger.service
if grep -qF '\$(date' %{buildroot}%{_unitdir}/luma-boot-logger.service; then exit 1; fi
grep -q 'UMask=0077' %{buildroot}%{_unitdir}/luma-boot-logger.service
grep -qF 'ExecStartPost=/usr/bin/find /var -maxdepth 1 -name "boot-*.log" -mtime +7 -delete' %{buildroot}%{_unitdir}/luma-boot-logger.service
grep -q 'WantedBy=multi-user.target' %{buildroot}%{_unitdir}/luma-boot-logger.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-boot-logger.service

# Call audio (M6, sessions 49/49b): q6voiced + routing + module loader
test -x %{buildroot}/usr/sbin/q6voiced
grep -aq '/usr/sbin/luma-call-audio.sh up' %{buildroot}/usr/sbin/q6voiced
grep -aq '/usr/sbin/luma-call-audio.sh down' %{buildroot}/usr/sbin/q6voiced
if grep -aq '/usr/local' %{buildroot}/usr/sbin/q6voiced; then exit 1; fi
test -x %{buildroot}/usr/sbin/luma-call-audio.sh
grep -q 'RX_CODEC_DMA_RX_0 Voice Mixer VoiceMMode1' %{buildroot}/usr/sbin/luma-call-audio.sh
grep -q 'TX_CODEC_DMA_TX_3' %{buildroot}/usr/sbin/luma-call-audio.sh
grep -q 'HPHL Switch' %{buildroot}/usr/sbin/luma-call-audio.sh
grep -q 'ADC1 Switch' %{buildroot}/usr/sbin/luma-call-audio.sh
test -x %{buildroot}/usr/sbin/q6voice-modules.sh
grep -q 'q6voice_dai' %{buildroot}/usr/sbin/q6voice-modules.sh
grep -q 'modprobe q6afe' %{buildroot}/usr/sbin/q6voice-modules.sh
grep -q 'modprobe q6core' %{buildroot}/usr/sbin/q6voice-modules.sh
grep -q 'q6afe' %{buildroot}/usr/sbin/q6voice-modules.sh
if grep -q 'mods-preport' %{buildroot}/usr/sbin/q6voice-modules.sh; then exit 1; fi
test -f %{buildroot}%{_unitdir}/q6voiced.service
grep -q 'ExecStart=/usr/sbin/q6voiced' %{buildroot}%{_unitdir}/q6voiced.service
grep -q 'EnvironmentFile=/etc/q6voiced.conf' %{buildroot}%{_unitdir}/q6voiced.service
grep -q 'Restart=on-failure' %{buildroot}%{_unitdir}/q6voiced.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/q6voiced.service
test -f %{buildroot}%{_unitdir}/q6voice-modules.service
grep -q 'Before=luma-adsp-start.service' %{buildroot}%{_unitdir}/q6voice-modules.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/q6voice-modules.service
test -f %{buildroot}%{_unitdir}/luma-audio-amp.service
grep -q 'modprobe snd_soc_tfa9874' %{buildroot}%{_unitdir}/luma-audio-amp.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-audio-amp.service
test -f %{buildroot}%{_sysconfdir}/q6voiced.conf
grep -q 'q6voice_card=0' %{buildroot}%{_sysconfdir}/q6voiced.conf
grep -q 'q6voice_device=2' %{buildroot}%{_sysconfdir}/q6voiced.conf
test -f %{buildroot}/usr/share/device-realme-reatoll/q6voiced/q6voiced.c
test -d %{buildroot}/usr/share/device-realme-reatoll/q6voiced/tinyalsa
grep -q '/usr/sbin/luma-call-audio.sh' %{buildroot}/usr/share/device-realme-reatoll/q6voiced/q6voiced.c
test -f %{buildroot}/usr/share/device-realme-reatoll/q6voiced/tinyalsa/LICENSE

# suspend enablement made permanent (user decision 2026-12-16)
test -f %{buildroot}%{_unitdir}/luma-uart-wakeup-off.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/luma-uart-wakeup-off.service
grep -q '88c000.serial' %{buildroot}%{_unitdir}/luma-uart-wakeup-off.service
grep -q 'WantedBy=sysinit.target' %{buildroot}%{_unitdir}/luma-uart-wakeup-off.service
test -f %{buildroot}/usr/lib/systemd/system-preset/99-luma-reatoll.preset
grep -q '^disable nosuspend.service$' %{buildroot}/usr/lib/systemd/system-preset/99-luma-reatoll.preset

%post
# Stale-file migration is NOT performed in this %post. rpm-ostree runs
# scriptlets in a sandbox where /var is read-only, so the verified backup
# root /var/lib/luma-reatoll-migration cannot be created (Errno 30, EROFS)
# and the whole deployment aborts (0.7.1-10.luma.1, Dec 25 staging F1).
# The migration now runs as a first-boot oneshot:
# luma-reatoll-etc-cleanup.service invokes luma-reatoll-migrate-stale,
# luma-rmtfs-migrate-stale (when rmtfs-reatoll is installed) and
# luma-reatoll-etc-cleanup-extended at boot time, when /var is writable.
# All three helpers stay packaged for the oneshot to invoke.
if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload || printf 'luma-reatoll-platform: daemon-reload deferred until reboot\n' >&2
fi
# A file in /etc/dconf/db/luma.d/ reaches gsettings only once the dconf system
# database is rebuilt: the shell reads the Prairie icon theme from it. Haptics
# need no dconf rebuild because feedbackd discovers the device theme itself.
# Never fail the transaction: without the rebuild the stock icon default stays
# in place, which is not a broken deployment.
if command -v dconf >/dev/null 2>&1; then
  dconf update || printf 'luma-reatoll-platform: dconf update failed, system defaults not applied\n' >&2
fi

%files
/usr/share/luma/display-geometry.json
/usr/share/feedbackd/themes/realme,reatoll.json
%config(noreplace) /etc/dconf/db/luma.d/03-luma-icons
%{_unitdir}/fprintd.service.d/10-luma-no-idle-exit.conf
%{_unitdir}/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf
%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
%{_unitdir}/luma-boot-logger.service
%{_unitdir}/multi-user.target.wants/luma-boot-logger.service
/usr/lib/modules-load.d/reatoll-fingerprint.conf
/usr/lib/tmpfiles.d/reatoll-goodixfp.conf
/usr/sbin/luma-reatoll-migrate-stale
/usr/sbin/luma-reatoll-etc-cleanup-extended
%{_unitdir}/luma-reatoll-etc-cleanup.service
%{_unitdir}/multi-user.target.wants/luma-reatoll-etc-cleanup.service
/usr/lib/systemd/system-preset/90-luma-reatoll.preset
/usr/sbin/msm-firmware-loader.sh
/usr/sbin/luma-ssc-layout.sh
/usr/libexec/luma-fwpart.sh
/usr/sbin/luma-ssc-sensor-ready.sh
/usr/sbin/luma-camera-bringup.sh
%{_unitdir}/luma-ssc-sensor-ready.service
%{_unitdir}/luma-camera-bringup.service
%{_unitdir}/rproc-adsp-recovery-off.service
%{_unitdir}/gdm.service.d/50-reatoll-sensors.conf
/usr/bin/msm-firmware-loader-unpack.sh
%{_unitdir}/msm-firmware-loader.service
%{_unitdir}/msm-firmware-loader-unpack.service
%{_unitdir}/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
%{_unitdir}/hexagonrpcd-sdsp.service.d/10-msm-firmware-loader.conf
%{_unitdir}/hexagonrpcd-ssc.service
%{_unitdir}/multi-user.target.wants/rmtfs.service
%{_unitdir}/multi-user.target.wants/tqftpserv.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-rootpd.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-ssc.service
%{_unitdir}/multi-user.target.wants/hexagonrpcd-sdsp.service
%{_unitdir}/multi-user.target.wants/msm-firmware-loader-unpack.service
%{_unitdir}/multi-user.target.wants/luma-camera-bringup.service
%{_unitdir}/sysinit.target.wants/rproc-adsp-recovery-off.service
%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
%{_unitdir}/reatoll-gpu-floor.service
%{_unitdir}/multi-user.target.wants/reatoll-gpu-floor.service
/usr/sbin/luma-audio-bootguard.sh
%{_unitdir}/luma-audio-bootguard.service
%{_unitdir}/multi-user.target.wants/luma-audio-bootguard.service
%{_unitdir}/iio-sensor-proxy.service.d/10-reatoll.conf
%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
%{_unitdir}/iio-sensor-proxy.service.d/60-reatoll-sensor-ready.conf
/usr/sbin/luma-sensor-ready-check.sh
/usr/lib/modprobe.d/reatoll-sensors.conf
/usr/lib/modprobe.d/reatoll-bringup.conf
/usr/lib/udev/rules.d/81-libssc-realme-reatoll.rules
/usr/lib/udev/rules.d/81-ssc-reatoll-sensors.rules
/usr/share/alsa/ucm2/Realme/reatoll/reatoll.conf
/usr/share/alsa/ucm2/Realme/reatoll/HiFi.conf
/usr/share/alsa/ucm2/conf.d/sm8250/Realme-reatoll.conf
/usr/share/wireplumber/wireplumber.conf.d/41-luma-alsa-ucm.conf
/usr/share/wireplumber/wireplumber.conf.d/42-luma-voice-fe.conf
/usr/share/device-realme-reatoll/socinfo/hw_platform
/usr/share/device-realme-reatoll/socinfo/platform_subtype
/usr/share/device-realme-reatoll/socinfo/platform_subtype_id
/usr/share/device-realme-reatoll/socinfo/platform_version
/usr/share/device-realme-reatoll/socinfo/revision
%config(noreplace) /etc/libcamera/ipa/simple/*.yaml
# M6 modem: deterministic bring-up, UIM provisioning, retries, rmtfs reatoll table
/usr/sbin/luma-modem-bringup.sh
%{_unitdir}/luma-modem-bringup.service
%{_unitdir}/multi-user.target.wants/luma-modem-bringup.service
%{_unitdir}/luma-qrtr-smd.service
%{_unitdir}/sysinit.target.wants/luma-qrtr-smd.service
%{_unitdir}/ModemManager.service.d/10-retry.conf
/usr/sbin/luma-uim-select.sh
%{_unitdir}/luma-uim-select.service
%{_unitdir}/multi-user.target.wants/luma-uim-select.service
# H4/QRTR post-flash hardware gate (manual, root-only; no unit references it)
/usr/sbin/luma-qrtr-hw-gate.sh
# rmtfs-reatoll (binary + rmtfs.service drop-in) ships from its own
# source-built rmtfs-reatoll package (Requires above).

# DIAG stack: diag-router/send_data and qcom-efsd ship from their own
# source-built packages (Requires above); the units stay here.
%{_unitdir}/luma-diag-router.service
%{_unitdir}/luma-efsd.service
%{_unitdir}/multi-user.target.wants/luma-diag-router.service
%{_unitdir}/multi-user.target.wants/luma-efsd.service

# PAS module loader orders after rmtfs (was live-only)
%{_unitdir}/luma-pas-module.service.d/30-after-rmtfs.conf
# Mobile data: no committed NM connection (docs/devices.md); the run-time
# generator creates the profile from the SIM on first boot.
/usr/sbin/luma-mobile-profile
%{_unitdir}/luma-mobile-profile.service
%{_unitdir}/sysinit.target.wants/luma-mobile-profile.service
# M2: deferred ADSP boot (patched qcom_q6v5_pas honors qcom,no-auto-boot);
# the module itself ships in kernel-modules-luma-reatoll (Requires above)
/usr/sbin/luma-adsp-start.sh
%{_unitdir}/luma-adsp-start.service
%{_unitdir}/sysinit.target.wants/luma-adsp-start.service
/usr/lib/modprobe.d/luma-pas-blacklist.conf
/usr/sbin/luma-pas-module.sh
%{_unitdir}/luma-pas-module.service
%{_unitdir}/sysinit.target.wants/luma-pas-module.service

# GNSS (session 54): LOC via QRTR, NMEA socket, geoclue network-nmea
/usr/sbin/gnssmon
/usr/sbin/qraw
/usr/sbin/nmea-sock
/usr/sbin/luma-gps.sh
%{_unitdir}/qcom-gps.service
%{_unitdir}/multi-user.target.wants/qcom-gps.service
%config(noreplace) %{_sysconfdir}/geoclue/conf.d/91-luma-gps.conf
%config(noreplace) %{_sysconfdir}/geoclue/conf.d/92-luma-maps.conf

# 0.6.15: boot-warning cleanup, config only
# default timezone: a UTC-neutral /etc/localtime symlink. EDS asserts on a
# NULL zone, so the file must exist, but the default no longer picks a
# country: the user or the installer sets their own zone.
%{_sysconfdir}/localtime
# shutdown watchdog: ask the APSS watchdog for a timeout it supports (no runtime wdt)
%config(noreplace) %{_sysconfdir}/systemd/system.conf.d/10-luma-reboot-watchdog.conf
%config(noreplace) %{_sysconfdir}/systemd/system.conf.d/30-luma-runtime-watchdog.conf
%config(noreplace) %{_sysconfdir}/systemd/journald.conf.d/50-luma-reatoll-journal-cap.conf
%config(noreplace) %{_sysconfdir}/systemd/system/sshd.service.d/10-luma-restorecon.conf
# /home and /srv are ostree symlinks: drop the base rules that only warn about it
%config(noreplace) %{_sysconfdir}/tmpfiles.d/home.conf
/usr/share/device-realme-reatoll/gnss/gnssmon.c
/usr/share/device-realme-reatoll/gnss/qraw.c
/usr/share/device-realme-reatoll/gnss/nmea-sock.c

# BT (session 49c): WCN3990 runtime-local, per-device BD address
/usr/sbin/luma-bt-addr.sh
%{_unitdir}/luma-bt-addr.service
%{_unitdir}/multi-user.target.wants/luma-bt-addr.service

# Call audio (M6, sessions 49/49b): q6voiced + routing + module loader
/usr/sbin/q6voiced
/usr/sbin/luma-call-audio.sh
/usr/sbin/q6voice-modules.sh
%{_unitdir}/q6voiced.service
%{_unitdir}/q6voice-modules.service
%{_unitdir}/luma-audio-amp.service
%{_unitdir}/multi-user.target.wants/q6voiced.service
%{_unitdir}/multi-user.target.wants/luma-audio-amp.service
%{_unitdir}/sysinit.target.wants/q6voice-modules.service
%{_unitdir}/luma-uart-wakeup-off.service
%{_unitdir}/sysinit.target.wants/luma-uart-wakeup-off.service
/usr/lib/systemd/system-preset/99-luma-reatoll.preset
%config(noreplace) %{_sysconfdir}/q6voiced.conf
/usr/share/device-realme-reatoll/q6voiced/q6voiced.c
/usr/share/device-realme-reatoll/q6voiced/tinyalsa

# GUI audio round 4 (kit 0.6.9-4): greeter persistent portal grants
/usr/lib/systemd/user-environment-generators/90-luma-greeter-data-home
/usr/sbin/luma-greeter-data-dir.sh
%{_unitdir}/luma-greeter-data-dir.service
%{_unitdir}/graphical.target.wants/luma-greeter-data-dir.service
%{_sysconfdir}/systemd/user/luma-app-permissions.service.d/10-luma-person-session.conf

%changelog
* Sun Dec 27 2026 Mistral Vibe <vibe@mistral.ai> - 0.7.1-15.luma.1
- Ship the visually signed-off simple-IPA tuning for the five usable cameras

* Sat Dec 26 2026 Luma OS reatoll editors - 0.7.1-14.luma.1
- R4 Wave (r4-ta-verify-gaps.md Q2, binary-verified GO):
  52-reatoll-goodixqsee-tuning.conf pins the whole study/stitch/
  liveness command class OFF (GQ_STUDY_MATCH=0, GQ_STUDY_FAIL=0,
  GQ_STUDY_ENROLL=0, GQ_STITCH=0, GQ_LIVENESS=0, GQ_STUDY_1079=0) —
  1086/1085 are TA-state writes and 1079 a 0x6400c-payload dump that
  the stock capacitive HAL never sends in normal flows. GQ_LIVENESS=0
  skips only the claim-time candidate 1079 probe; the enroll safety
  checks (table ground truth + post-save 1079 commit probe) stay
  armed. All C1 security pins (GQ_SESSION_RECREATE=0, GQ_EPOCH_HEAL=0,
  GQ_SELFHEAL=0, GQ_RECREATE_ON_TA_DEAD=0, GQ_INSTALL_VERIFY=0,
  GQ_GF_REOPEN=2, GQ_FAST_WARM=0) and verify/screen-off unlock
  settings (GQ_PUMP_MODE=burst, GQ_IDENTIFY_RETRIES=3,
  GQ_VERIFY_WINDOW=120) are 100% intact. %check now greps the new
  =0 pins. Pairs with libfprint reatoll9.

* Sat Dec 26 2026 Luma OS reatoll editors - 0.7.1-13.luma.1
- R3-Fix-2 Wave: 52-reatoll-goodixqsee-tuning.conf sets
  GQ_STUDY_ENROLL=0 (was =1) — match the driver's clean v53 default so
  the 1012 save directly commits without the extra 1086 study pair's TA
  heap pressure right before save (r3-fp-deep-audit.md §5.2). All C1
  security pins (GQ_SESSION_RECREATE=0, GQ_EPOCH_HEAL=0, GQ_SELFHEAL=0,
  GQ_RECREATE_ON_TA_DEAD=0, GQ_INSTALL_VERIFY=0, GQ_GF_REOPEN=2,
  GQ_FAST_WARM=0) and verify/screen-off unlock settings
  (GQ_PUMP_MODE=burst, GQ_IDENTIFY_RETRIES=3, GQ_VERIFY_WINDOW=120)
  are 100% intact.

* Fri Dec 26 2026 Luma OS reatoll editors - 0.7.1-12.luma.1
- Replace the %%post stale-/etc migration with a packaged first-boot oneshot:
  luma-reatoll-etc-cleanup.service. rpm-ostree runs scriptlets in a sandbox
  where /var is read-only, so the migration's backup root under
  /var/lib/luma-reatoll-migration cannot be created (Errno 30, EROFS) and
  the whole deployment aborted (0.7.1-10.luma.1, Dec 25 staging F1). The
  oneshot runs at boot time when /var is fully writable, is idempotent via
  a state stamp in /var/lib/luma-reatoll-etc-cleanup/.done, and is ordered
  Before fprintd.service, rmtfs.service, gdm.service, display-manager.service
  and the stale luma-* units it removes. It invokes the existing
  luma-reatoll-migrate-stale, luma-rmtfs-migrate-stale (tolerating
  rmtfs-reatoll absence via the '-' prefix) and the new
  luma-reatoll-etc-cleanup-extended helper, which covers the orphaned /etc
  paths from the Wave-1 audit section 1.4.2 (gdm and display-manager masks,
  luma-gdm-autostart, luma-touch-bringup, luma-serial-console, nosuspend,
  luma-grow-root, luma-audio-bootguard and luma-pas-module drop-ins) with
  the same allow-list + two-phase backup + inode-verified unlink security
  model. Enabled via both 90-luma-reatoll.preset and a static
  multi-user.target.wants symlink so existing rpm-ostree phones run it on
  the very next boot. %%post keeps only systemctl daemon-reload and dconf
  update; %%check now rejects any %%post reference to migration helpers or
  /var writes, verifies the oneshot unit with systemd-analyze verify, and
  dry-runs the extended helper against the buildroot.
* Fri Dec 25 2026 Luma OS reatoll editors - 0.7.1-@RELEASE@
- Compliance cleanup: /etc/localtime now points to UTC instead of
  Europe/Rome, a neutral default that keeps evolution-data-server
  from asserting on a NULL zone while a user picks their own zone.
  The package URL points at github.com/SimplyLuma/luma.
* Fri Dec 25 2026 Davide Ariel Rossolato <arielrossolato@gmail.com> - 0.7.1-11.luma.1
- Make stale-file migration opt-in. The 0.7.1-10.luma.1 %post aborted the
  rpm-ostree transaction: /var is read-only in the scriptlet sandbox, and the
  allow-list targets files the reatoll initramfs recovery block recreates at
  every boot. No payload change; migration now runs only when
  /etc/luma-reatoll-migration.enable exists.
* Fri Dec 25 2026 Davide Ariel Rossolato <arielrossolato@gmail.com> - 0.7.1-10.luma.1
- Unified Beta 2 platform build from merge/reatoll-beta2: agent,
  integration and checkpoint lines merged and reconciled (gate commit
  e08233ed9 lineage). Release bumped 9 -> 10 because the phone runs
  0.7.1-9.luma.1 built from a different spec and source tree; shipping
  the unified payload under the same NEVR would make the rpm-ostree
  transaction ambiguous and rollback dishonest.
* Thu Dec 24 2026 Luma OS reatoll editors - 0.7.1-@RELEASE@
- Revert the never-deployed s5k3m5sx camera rename to the phone-verified
  s5k3m5 lineage: the flashed donor DTB binds samsung,s5k3m5, the running
  v24 kernel builds s5k3m5.ko, and the camera E2E gate (reatoll1.10
  lineage) passed with s5k3m5. The s5k3m5sx rename was tied to the
  diverged git-tree DTS that no shipped boot image carries. The IPA
  tuning file is renamed back to s5k3m5.yaml and the bring-up script
  modprobes s5k3m5 again.

* Thu Dec 24 2026 Luma OS reatoll editors - 0.7.1-@RELEASE@
- H4/QRTR remediation: ship luma-qrtr-hw-gate.sh, the minimal manual
  post-flash hardware gate (G1 sustained kernel QRTR error rate, G2
  diag-router server-queue drain via a temporary removed-afterwards
  kprobe, G3 luma-uim-select NRestarts stability). H1 hardening makes
  absent/inactive units, invalid counters, and all journal/kprobe/trigger/
  trace failures hard FAIL rather than SKIP or vacuous PASS. It is
  deliberately not referenced by any systemd unit; %check enforces that.
  Pending until the later build/flash phase - not claimed to pass here.
- H4/QRTR userspace churn fixes: luma-uim-select treats no-SIM as a
  quiescent exit 0 with bounded capped-backoff probes plus
  StartLimitIntervalSec/StartLimitBurst; luma-gps.sh uses bounded
  backoff and a dedicated quiescent exit 69 honored via
  RestartPreventExitStatus=69 in qcom-gps.service; luma-modem-bringup.sh
  QMI waits use bounded capped backoff (same churn class, one-time boot
  burst). Synthetic no-SIM/SIM/bounded-retry tests live in
  devices/realme/reatoll/tests/test_realme_reatoll_qrtr_churn.py.

* Thu Dec 24 2026 Luma OS reatoll editors - 0.7.1-@RELEASE@
- Beta 2 agent-merge integration: %check ships the s5k3m5sx sensor tuning
  name (camera E2E lineage), and the platform owns
  /usr/libexec/luma-fwpart.sh, the single slot/mount resolver sourced by
  luma-ssc-layout.sh and msm-firmware-loader.sh. fprintd-heal.service and
  fprintd-heal.timer stay unowned phone-side hotfixes: a periodic fprintd
  restart recreates the goodixfp TA session and would reset the
  anti-bruteforce counter (C1), so the RPM must not ship or enable them.

* Thu Dec 24 2026 Luma OS reatoll editors - 0.7.1-@RELEASE@
- BT round 2: remove the fixed public address and invalid placeholder.
  luma-bt-addr.sh now validates a locally administered unicast address,
  generates one from /dev/urandom when absent, stores it mode 0600 under
  /var for stable pairing, and fails nonzero on invalid input or btmgmt
  errors without logging the address. %check rejects hardcoded addresses.
- Boot logger round 2: use the proven single-quote, percent-escaped ExecStart
  form (the legacy backslash-dollar form fails in the inner shell), retain
  UMask=0077 and 7-day rotation, and explicitly install the
  multi-user.target.wants symlink so the packaged service runs every boot.
- Wire the canonical fprintd no-idle-exit drop-in into the platform RPM.
  Add a two-phase backed-up migration for only the known unowned boot
  logger, heal, cal-stage, Wi-Fi-MAC and fprintd drop-in paths; unrelated
  administrator files are preserved and backup failure removes nothing.
  The migration runs at deployment and is tested only against temporary
  roots and an empty rpmbuild build root here, never against the phone.


* Thu Dec 24 2026 Luma OS reatoll editors - 0.7.1-@RELEASE@
- C1 phase 1: keep fprintd-heal.service/timer and all active enablement,
  %check and %files references removed. The libfprint patch removes
  high-level TA/session healing functions, gates and call sites plus
  mid-claim rerolls; drop-in environment pins are defense-in-depth and
  migration protection for older deployed drivers. Deployment still requires
  packaged stale-unit migration and physical-finger lockout testing.


* Thu Dec 24 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-@RELEASE@
- Security fixes from the Dec 2026 review (C1/C3): pin GQ_SESSION_RECREATE=0
  and GQ_EPOCH_HEAL=0 in the fprintd goodixqsee drop-in (both driver knobs
  default to ON and a TA reload resets the anti-bruteforce counter —
  fingerprint lockout bypass); luma-mobile-profile now writes
  autoconnect=false and home-only=true (no automatic mobile data attach,
  no roaming attach); %%check updated to match.

* Fri Dec 18 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-@RELEASE@
- Install the canonical Realme 6 Pro display-cutout profile for the Shell and
  verify its identity, Davide-approved Nura camera/corner geometry and payload
  hash. Target-Realme rendering and four-rotation safe-area qualification
  remain separate Beta hardware gates.
- Coordinate the R13+R7 D2 FastRPC mapping: ADSP root-PD and SSC use
  /dev/fastrpc-adsp, SDSP remains /dev/fastrpc-sdsp, and the fastrpc-* udev
  ownership/mode rule is preserved. Pin all three mappings in %%check.

* Fri Dec 18 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-9.luma.1
- Make the on-screen keyboard button pulse perceptible on reatoll: real
  Shell key testing showed the native 20 ms, 0.8-strength pulse was not
  felt, while 100 ms at 1.0 was user-confirmed through the same OSK path.
  Update only button-pressed to 100 ms, magnitude 1.0, count 1; all other
  feedback entries remain unchanged.
- Pin the user-confirmed pulse in %%check and the reatoll device tests.
* Fri Dec 18 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-8.luma.1
- Fix on-screen keyboard haptics at the root: feedbackd does not load
  system-installed named custom themes, so theme='luma' fell back to the
  stock 7 ms, 0.2-strength button pulse. Ship the tuning as
  realme,reatoll.json with name $device; native devicetree-compatible lookup
  merges it over default and selects the tuned 20 ms, 0.8-strength pulse.
  Remove the obsolete dconf default; no feedbackd patch is needed.
- Pin the native device-theme contract in %%check and the reatoll device
  tests, including legacy-file absence and the tuned button-pressed pulse.
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-7.luma.1
- No NetworkManager connection is shipped anymore: docs/devices.md requires
  mobile data profiles to be created from the SIM at run time.
  luma-mobile-profile.service (sysinit, before NetworkManager) writes the
  luma-mobile profile on first boot only when none exists; it carries no
  APN and no SIM pin, so ModemManager still resolves the operator APN from
  the inserted SIM, and a user-edited profile is never overwritten.
- reatoll-platform.tar is no longer committed: docs/devices.md keeps src/
  source-only. scripts/mobile/build-reatoll-platform.sh assembles it from
  the committed root/ tree at build time.
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-6.luma.1
- The luma-mobile gsm profile is carrier-neutral: the hardcoded apn=[carrier-redacted]
  is gone (ModemManager auto-APN resolves the operator APN from the
  inserted SIM), the profile is no longer pinned to one SIM ICCID and
  home-only=false so roaming SIMs work too. Any carrier's SIM now
  registers and gets data with no profile edit.
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-5.luma.1
- gnssmon, qraw, nmea-sock and q6voiced are compiled in %%build from the
  sources the package already ships under usr/share/device-realme-reatoll
  (q6voiced links libdbus plus the vendored tinyalsa static lib,
  BSD-3-Clause, committed in the platform tree); the prebuilt ELFs are
  gone from the tree. The last prebuilt payload is out of the kit.
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-4.luma.1
- The DIAG binaries become source-built packages: diag (andersson/diag
  snapshot 23c12c1: diag-router + send_data) and qcom-efsd
  (catxeon/qcom-efs-browser v1.4.9 daemon), both BSD-3-Clause, built by
  scripts/mobile/build-diag-reatoll.sh. The platform package keeps the
  luma-diag-router/luma-efsd units and now Requires both packages
  instead of shipping the prebuilt ELFs.
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-3.luma.1
- Drop the prebuilt /etc/luma-modules/qcom_q6v5_pas.ko: the patched module
  (qcom,no-auto-boot) is built from the sm7125 tree and ships in the
  kernel-modules-luma-reatoll RPM; luma-pas-module.sh now modprobes it by
  name (the blacklist only stops alias-driven auto-load). The stale
  mods-audio-reatoll1.10.tar (superseded by the full-tree modules rebuild)
  is gone from the kernel-modules source directory.
* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-2.luma.1
- rmtfs-reatoll becomes a source-built package: upstream rmtfs 1.3 plus
  patches/rmtfs/reatoll/ (OEM NV RAM shadow + /oppo/oem_partion synthesis),
  built by scripts/mobile/build-rmtfs-reatoll.sh; the platform package
  now only Requires it instead of shipping the prebuilt ELF and the
  rmtfs.service drop-in. Full read/write audit in patches/rmtfs/README.md.
* Wed Dec 16 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.1-1.luma.1
- Suspend enablement made permanent (user decision 2026-12-16): new
  luma-uart-wakeup-off.service (sysinit.target.wants) disables the
  88c000.serial UART wakeup at every boot - wake IRQ 144 (msmgpio 41,
  88c000.serial:wakeup) fired ~0.5-1.2 s after every s2idle entry and woke
  the phone instantly; new preset 99-luma-reatoll.preset keeps
  nosuspend.service disabled so sleep is never blocked on this device.
  Wake path is the power button (pwrkey wakeup enabled); WoWLAN magic-packet
  is armed but ath10k_snoc does not wake on it. Soak evidence: 5/20 suspend
  cycles clean 2026-12-16 (<internal-host> <workspace>/suspend-soak-*.log); remaining 15
  cycles + incoming-call wake still open.
- Silence gnssmon debug logging (user decision 2026-12-16, GPS proven
  end-to-end): drop the cycle/sid, first-NMEA hex dump, inj-time/pos/orbits,
  engine-state, pos-report and unknown-ind prints; keep only the two
  self-healing events (nmea silence restart, engine locked recycle).
  %%check updated: negative pos-report pin + positive silence pin.
* Wed Dec 16 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.7.0-1.luma.1
- Instrumentation teardown (wedge hunt closed at proven root cause: UFS
  write-path stall, wedge #6): remove luma-serial-console.service,
  luma-watchdog v4 (service, timer, /usr/libexec/luma-watchdog.sh),
  99-sysrq-wedge.conf and 20-luma-log-witness.conf.
- Fix the reason instead of filtering the symptom: gnssmon now logs the
  pos-report status only on CHANGE (it was 1 Hz, ~20% of all journal
  traffic), so the qcom-gps LogFilterPatterns override is gone. The
  phone-side /etc/systemd/system.conf drift (LogTarget=kmsg,
  LogLevel=debug) is deleted at deploy; systemd defaults (journal/info)
  apply, making the log-witness drop-in redundant.
- Kept by decision: 30-luma-runtime-watchdog.conf (RuntimeWatchdogSec=30s
  unattended-recovery safety net; stale pstore comment fixed) and
  50-luma-reatoll-journal-cap.conf (SystemMaxUse=512M until the base
  ships a phone-sensible cap).
* Wed Dec 16 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.21-1.luma.1
- luma-watchdog v4.1: guard the WITNESS marker write with a character-device
  test. On 0.6.19/0.6.20 boots the initramfs gadget carries NCM only, so
  /dev/ttyGS0 does not exist during early boot; the first marker tick (30 s
  in, before luma-serial-console.service binds the ACM function at ~2 min)
  created a REGULAR file at /dev/ttyGS0, which then blocked devtmpfs from
  ever creating the real node: every marker landed in that file (wmark: ok
  was a file write) and none reached the serial witness. With the guard the
  ticks report wmark: no-ttyGS0 until the gadget binds, the node is created
  cleanly, and markers flow from the first bound tick on.
* Wed Dec 16 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.20-1.luma.1
- Fix two 0.6.19 deployment bugs found on the first 0.6.19 boot:
- luma-serial-console.service: the ExecStart shell tests were missing a space
  before the closing bracket (sh: missing bracket, three times), so the UDC
  unbind never ran and the ACM link into the still-bound gadget failed with
  EINVAL: no ttyGS0, no ttyACM0 on the host, witness chain down. Rewritten
  test-free with single-quoted args: zero backslash escapes anywhere in the
  unit (escaping-leak law), unconditional unbind, add acm.GS0, rebind.
  Verified live on the phone (g1 = ncm + acm bound, ttyGS0 up, WITNESS
  markers flowing) before shipping.
- luma-watchdog.sh moved from /usr/local/bin to /usr/libexec: on ostree
  /usr/local is a symlink to /var/usrlocal, so kit deploys never update
  files there (the phone kept running watchdog v3 after the 0.6.19 deploy,
  zero WITNESS markers until the v4 script was pushed manually).
  /usr/libexec is a real /usr path and layers correctly.
* Wed Dec 16 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.19-1.luma.1
- Wedge #6 (2026-12-16 12:55) caught red-handed by the hung-task detector on
  the serial console: UFS write-path stall (systemd-journal, auditd and
  luma-vitals hung in D-state on ext4/jbd2 ftruncate/fsync/fdatasync while
  the kernel stayed alive). Instrumentation audit fixes:
- luma-watchdog v4: WITNESS marker to ttyGS0 before any storage I/O,
  timeout-guarded log append with a WLOG-STALL serial beacon, cheap cgroup
  scan (one grep, not one fork per cgroup), tail-based tick-gap probe;
- luma-serial-console.service now ships in the kit: no modprobe g_serial (it
  stole the UDC from gadget g1 and killed NCM networking every boot), UDC
  fallback bind so NCM + ACM coexist, dmesg -n 4 (the old -n 7 was a no-op);
- qcom-gps.service: LogFilterPatterns drops the 1 Hz pos-report journal spam
  (about 20% of all journal traffic);
- new drop-in 30-luma-runtime-watchdog.conf: RuntimeWatchdogSec=30s (the
  APSS WDT 32 kHz/20-bit ceiling is ~32 s) so a full pid-1 freeze recovers
  via a warm reset that pstore survives;
- new drop-in 50-luma-reatoll-journal-cap.conf: SystemMaxUse=512M.
- ship the sysrq-255 soak sysctl in the kit (the /etc-only copy did not
  survive rpm-ostree redeploys).
* Wed Dec 16 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.18-1.luma.1
- Witness and correctness fixes from the three-agent wedge investigation:
- new drop-in /etc/systemd/system.conf.d/20-luma-log-witness.conf restores
  LogTarget=journal + LogLevel=info over the unowned /etc/systemd/system.conf
  drift (kmsg+debug starves the journal witness exactly when the kernel wedges);
- rproc-adsp-recovery-off.service resolves the ADSP remoteproc BY NAME
  (bootguard v3.1 pattern): since the modem got qcom,no-auto-boot the ADSP is
  remoteproc1, so the hardcoded remoteproc2 was disabling auto-recovery on the
  CDSP and the s2idle workaround hit the wrong processor;
- luma-qrtr-smd.service comment now names luma-audio-bootguard.sh as the third
  sanctioned qrtr_smd load site;
- %check now actually gates: set -e plus if/exit-1 form for negative pins
  (rpm does not errexit build sections; 0.6.2..0.6.17-2 shipped with a
  violated pin), remoteproc pins rescoped to non-comment lines, new pins for
  the by-name recovery unit and the log-witness drop-in.
* Tue Dec 15 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.17-2.luma.1
- Repair luma-sensor-ready-check.sh: the 0.6.17-1 file shipped literal
  backslash-quotes (grep -q \"true\" and the echo line), so the readiness gate
  could never match busctl output and iio-sensor-proxy cycled into its start
  limit within minutes of boot. Fixed the two lines, added %check regression
  pins: no backslash anywhere in the script and the exact working grep pattern.
- Emergency /etc drop-in (70-reatoll-sensor-ready-disable.conf, ExecStartPost
  reset) that stabilized 0.6.17-1 must be removed once this release is active.
* Tue Dec 15 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.17-1.luma.1
- Fix the SSC sns_registry boot race without touching the hexagonrpcd-ssc
  ordering that sets the luma-audio-bootguard firing window (the 0.6.15
  death): iio-sensor-proxy gains an ExecStartPost readiness check
  (luma-sensor-ready-check.sh, loop-counter bounded, no bash SECONDS: the
  NTP clock step would expire a wall-clock deadline) that fails the unit
  until HasAccelerometer is true, so Restart=always re-enumerates a partial
  sensor set instead of keeping it for the whole boot; StartLimit raised to
  300 s / 20 bursts. hexagonrpcd-ssc.service stays byte-identical, pinned
  in %check.
* Tue Dec 15 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.16-2.luma.1
- Roll the live-verified reatoll config into the kit (drift audit against the
  running phone): geoclue 91 gains the [luma-gps-test] agent, 92 gains the
  [luma-maps] section (Maps portal grant verified live), new sshd drop-in runs
  restorecon -R /var/roothome/.ssh
  at start (wipe/reinstall safety).
* Tue Dec 15 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.16-1.luma.1
- hexagonrpcd-ssc: revert the 0.6.15 ordering change (After=luma-adsp-start,
  RestartSec 5). The ordering delayed luma-audio-bootguard past the boot-time
  NTP clock step, so the bootguard's ADSP remoteproc cycle moved from ~49 s
  (proven safe, 5+ boots) to ~170 s into the running desktop and killed the
  phone with an external reset on 2/2 boots. Restores the exact 0.6.14 unit.
  The sns_registry race returns for now; it will be fixed separately without
  touching the bootguard's firing window.
* Mon Dec 14 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.15-1.luma.1
- hexagonrpcd-ssc: order it after luma-adsp-start so the SSC registry is
  published before the fastrpc server attaches (the boot log was full of
  "Could not find local interface sns_registry"), and raise RestartSec to 5s.
- Ship /etc/localtime -> Europe/Rome: evolution-data-server asserted on a NULL
  default timezone eight times per boot.
- system.conf.d drop-in with RebootWatchdogSec=30s: systemd-shutdown asked the
  APSS watchdog for 10 min, the driver answered EINVAL and logged an error.
  Config only, no runtime watchdog is armed.
- /etc/tmpfiles.d/home.conf override: stop the /home and /srv "already exists
  and is not a directory" warnings on this ostree image.

* Mon Dec 14 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.14-1.luma.1
- GPS app path: pre-authorize org.projectluma.Maps in geoclue conf.d
  (92-luma-maps.conf) and set UMask=0000 on qcom-gps.service so the NMEA
  socket /var/run/gps-nmea.sock is connectable by the geoclue user (it was
  root 0755 and geoclue logged "Failed to connect to NMEA service: Permission
  denied"). The Location portal also needs org.gnome.system.location
  enabled=true, a user setting, not shipped here.
* Mon Dec 14 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.13-1.luma.1
- Sync the platform tar with root/: ship the luma-watchdog v3 wedge witness
  (service, timer, script) and the fprintd 52-reatoll-goodixqsee-tuning
  drop-in. The committed tar was stale, so 0.6.11 silently shipped neither
  and the phone ran them as unpackaged /etc copies.
* Mon Dec 14 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.12-1.luma.1
- The reatoll haptic theme (feedbackd luma.json) and Prairie as the default
  icon theme, as unlocked dconf defaults, with the dconf system database
  rebuilt in %post. The shell reads both from there: the theme name drives the
  motor and Prairie carries the lumaui-* symbols the shell draws (Adwaita does
  not, so a Luma symbolic icon fell back to image-missing, which is how the
  Torch quick toggle showed a white square).
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.11-1.luma.1
- fprintd drop-in DeviceAllow for the goodixqsee nodes: the unit's
  own allowlist (usb, spi, hidraw, cros_fp) does not cover misc 10:259
  or qseecom 244:0, and GLib g_file_test probes with faccessat(F_OK),
  which the cgroup device BPF answers with EPERM, so fprintd logged
  "fingerprint device nodes missing" and ignored the reader
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.10-1.luma.1
- Fingerprint stack enablement: fprintd drop-in opening the goodixfp
  supplicant state trees under ProtectSystem=strict, modules-load.d for
  goodix_fp_tee, tmpfiles.d for the state dirs and the fprintd-heal
  timer (gqreheal pattern: a fresh fprintd clears accept/reject epochs
  and recreates the TA session)
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.9-5.luma.1
- Mic recordings were too faint: the WCD937x TX_DEC0/DEC1 digital gains
  sit at 0dB (driver default 84); the UCM Mic device now arms them at
  +24dB (108), user-verified level. The greeter data dir is created by
  the luma-greeter-data-dir service instead of a tmpfiles rule
  (gdm-greeter is a systemd DynamicUser, unknown at early-boot
  systemd-tmpfiles time; the service waits for the user and creates
  the dir with the state/config ownership)
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.9-4.luma.1
- GUI audio round 4: the UCM Receiver device is mono (the sm8250-style
  BE fixup forces RX_CODEC_DMA_RX_0 to 1ch; a 2ch UCM device made ACP
  open the FE stereo and the earpiece played static); the greeter keeps
  its portal grants across reboots (90-luma-greeter-data-home user
  environment generator points XDG_DATA_HOME at the persistent seat
  data dir, the luma-reatoll-greeter-data tmpfiles rule creates it, and
  the luma-app-permissions person-session mask lets the permission
  dialog service run in the greeter session); the S24 playback/capture
  garble itself is fixed in the kernel-modules kit (reatoll1.11,
  q6asm-dai S16-only FE formats)
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.9-1.luma.1
- GUI audio: UCM Speaker and Earpiece playback devices (the DPCM
  FE-to-BE mixer arming verified live; the old playback-FE-not-wired
  comment was the unconnected-BE EINVAL, not DT wiring) and the
  wireplumber rule that keeps the q6voiced voice FE (hw:0,2) out of
  the PipeWire ALSA monitor
* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.9-2.luma.1
- GUI audio E2E verified live (speaker + mic stream through PipeWire):
  WirePlumber defaults ALSA cards to ACP without UCM and the split-mode
  probe fails on this card because a DPCM FE returns EINVAL at open while
  no BE route mixer is armed. Fix follows the working FP6 pattern
  (luma-fp6-platform): 41-luma-alsa-ucm.conf forces ACP+UCM
  (api.alsa.use-acp/use-ucm on alsa_card.platform-sound) and the UCM
  SectionVerb now arms the three FE->BE route mixers (TERT_MI2S_RX and
  RX_CODEC_DMA_RX_0 into MultiMedia1, TX_CODEC_DMA_TX_3 into
  MultiMedia2) so the FEs probe cleanly; each playback device sets both
  route mixers so Speaker/Receiver port switching re-routes the shared
  FE. Earpiece renamed Receiver so the Speaker profile sorts first and
  becomes the default ("HiFi (Mic, Speaker)"); Comments shortened to
  clean sink/source names. Verified: default Speaker sink + Mic source,
  pw-play/pw-record stream, profile switch to Receiver works.

* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.9-3.luma.1
- Cold-boot fix: drop the Speaker/Receiver ConflictingDevice split so ACP
  builds ONE HiFi profile with both as ports of a single sink. With two
  conflicting-device profiles, ACP probes hw:0,0 once per profile and the
  second open hits snd_pcm_hw_params ENOMEM (the q6asm ADSP session of the
  first probe is not released yet), so the Speaker profile came up hidden
  and the earpiece became the only sink. Single profile = single probe;
  port switching (default Speaker, PlaybackPriority 200) re-routes the
  shared MultiMedia1 FE via the per-device mixer sequences.

* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.8-1.luma.1
- IMEI restore rolled into the kit (session 56): rmtfs-reatoll is the
  0.6.8 oemsyn build - the oem_partion synthesis is now self-configuring:
  dev4 auto-reads from the first 4 raw bytes of
  /sys/devices/soc0/serial_number (the exact Android rmt_storage
  semantics; RMTFS_OEM_DEV4 still overrides for testing) and the dyc/sta
  container units are read at runtime from the oppodycnvbk/oppostanvbk
  partitions at +0x200 (md5-verified byte-identical to the extracted
  .bin copies, which stay as the /var/lib/rmtfs fallback). Verified
  live with NO env drop-in: dev4=0x32303731 source=serial_number, both
  units sourced from the partitions, modem boot restore OK, factory IMEI
  intact and the home carrier connected, and the same after a full reboot.
- DIAG stack rolled in (session 52): diag-router (andersson/diag build)
  attaches to the modem DIAG service over QRTR and republishes it on the
  bus, qcom-efsd serves the EFS JSON API on the abstract qcom_efsd
  socket (its QRTR transport needs diag-router running), send_data is
  the raw-DIAG client tool. New luma-diag-router.service +
  luma-efsd.service (multi-user, Restart=on-failure/15s) replace the
  manual /var/tmp start scripts: the DIAG daemons now auto-start at boot.
- luma-pas-module.service.d/30-after-rmtfs.conf shipped (was live-only):
  the PAS module loader now orders after and wants rmtfs.
- GNSS binaries synced to the live-verified session-52 builds: the kit
  0.6.4 binaries had never actually run on the phone (the live /etc
  qcom-gps.service shadowed the kit unit and pointed at /usr/local/bin).
- Audit (live vs 0.6.7): the /etc rmtfs drop-ins (10-oppostanvbk with
  the /usr/local/sbin path and 20-oemdev4), the /etc qcom-gps.service
  and ModemManager 10-retry.conf shadows, the hexagonrpcd-ssc /etc
  drop-ins, the empty hexagonrpcd-adsp-sensorspd.service, the
  /usr/local/sbin rmtfs + .pre-* backups and the luma-remoteproc-quiet /
  luma-ssc-layout / luma-ssc-postboot leftovers are all superseded by
  kit files - remove them at the post-compose cleanup. Keep-live:
  /var/lib/rmtfs/oem_*.bin (runtime fallback), ept/qlist and the
  /var/tmp DIAG work files (session debug tools), the fprintd / sshd /
  lpass / nosuspend tweaks (luma base layer, not platform scope).
* Fri Dec 11 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.7-1.luma.1
- Boot-race root-caused and fixed (session 57, verified live): the v3
  modem bring-up lost the udev-coldplug race on the first 0.6.6 boot
  (it ran 1s before the remoteprocs registered), so qrtr_smd never
  loaded: the auto-booting modem fell into the DOG stalled-init crash
  storm (one crash every ~40s) and the ADSP booted without QRTR, so it
  never opened apr_audio_svc - no soundcard, no wifi (the ath10k
  pinctrl supplier is the APR AFE clock-controller), no modem in
  ModemManager, and the boot watchdog reboot-looped the phone.
- luma-modem-bringup v4: WAIT for remoteproc registration (60s) before
  anything; if the modem auto-booted, stop it FIRST (ends any storm,
  protects the EFS age pair), load qrtr_smd in the safe offline window,
  start it; one second-chance cycle if QMI is not reachable. The
  180s crash-window wait is gone: never wait for a crash to happen.
- New luma-qrtr-smd.service (sysinit, Before=luma-adsp-start, required
  by it): the ADSP opens apr_audio_svc exactly once at handover and
  never retries, so it must never boot without QRTR.
- q6voice-modules.sh: the missing modprobe q6core restored (live-script
  parity; the live /usr/local version always loaded it).
- luma-audio-bootguard: loads qrtr_smd before cycling the ADSP, so the
  recovery is self-sufficient even if the bring-up failed.

* Fri Dec 11 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.6-1.luma.1
- Call audio (M6, sessions 49/49b) rolled into the kit: q6voiced (rebuilt
  from the build-host source with the kit path /usr/sbin/luma-call-audio.sh; the
  session-49b ordering fix - mixer routing BEFORE pcm_open - now
  committed) watches the ModemManager DBus call state and opens hw:0,2
  (VoiceMMode1) on call start; luma-call-audio.sh carries the verified
  NAME-based earpiece + main-mic mixer recipes; q6voice-modules.service
  loads the q6voice port modules at sysinit (modprobe form: the modules
  ship in kernel-modules reattoll1.10) with the q6afe boot-race wait;
  luma-audio-amp.service loads the tfa9874 amplifier module. The
  synthetic-DBus E2E chain (q6voiced -> mixers -> hw:0,2 open+prepare ->
  ADSP standalone voice session create) was verified live before the
  roll-in; the /usr/local live copies are removed at the post-compose
  cleanup. Requires: alsa-utils added (amixer)

* Fri Dec 11 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.5-1.luma.1
- Bluetooth online (session 49c): the WCN3990 controller comes up
  HCI_UNCONFIGURED with the distro crnv21.bin NVM template (zero BD
  address, invisible to bluez: kernel mgmt read_index_list excludes
  unconfigured controllers). luma-bt-addr.service sets the public
  address before bluetoothd (superseded by the runtime-local generator in round 2)
  starts; the script is idempotent and every btmgmt call is
  timeout-wrapped (3 retries, unit TimeoutStartSec=90) so it can never
  block the boot - the un-hardened version once stalled a boot
  transaction for 25+ minutes. Verified live across three clean
  reboots: the controller auto-registers powered with the right
  address and is visible to bluez.

* Fri Dec 11 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.4-1.luma.1
- GNSS online (session 54, nura parity): gnssmon (the nura gnssmon-v9
  source, unchanged) streams NMEA from the ADSP LOC service over
  AF_QIPCRTR and answers the modem time-inject request; qraw re-derives
  the lost nura qraw tool (QMI_LOC GET/SET_ENGINE_LOCKED) and unlocks the
  GNSS engine - without the unlock the engine reports session status 7 and
  never fixes; nmea-sock replaces socat and serves the stream on
  /var/run/gps-nmea.sock; the geoclue network-nmea drop-in consumes it
  (source accuracy 8). qcom-gps.service starts the chain at boot with
  Restart=always. Verified live: engine unlock, NMEA flow, satellites
  tracked, geoclue client E2E location delivered. Sources ship under
  /usr/share/device-realme-reatoll/gnss.

* Fri Dec 11 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.3-1.luma.1
- rmtfs-reatoll synced to the session-52 instrumented rmtfs 1.3 build (the
  binary the phone has been running since session 52): same reatoll storage
  table, plus the per-partition oem shadow logging ([shadow] write/sync lines
  to stderr) and the RMTFS_OEM_WRITABLE=1 escape hatch that disables the
  shadow (identity partitions stay read-only-by-shadow unless explicitly
  unshadowed at runtime)
- NetworkManager gsm profile luma-mobile (apn=[carrier-redacted], autoconnect, priority
  below wifi): verified live on the [carrier-redacted] LTE registration - MM leaves the
  qmapmux0.0 bearer interface unconfigured after a bearer connect, NM applies
  the carrier IP/gateway/routes itself; without the profile data needs manual
  ip link/ip addr setup after every connect. The profile is 0600 (NM refuses
  group/world-readable keyfiles) and noreplace (user edits survive updates)

* Fri Dec 11 2026 Davide Rossolato <davide@arielrossolato.net> - 0.6.2-1
- modem bring-up v3 for the qcom,no-auto-boot DT era (kernel fork
  eb84fe3767a4, boot-842): load qrtr-smd while the modem is offline, then
  start it with rmtfs/tqftpserv serving - EFS mounts immediately, the
  first-instance DOG crash never happens (v2 crash-window dance kept as
  a fallback for DTs without the property)
- luma-modem-bringup.service: After=msm-firmware-loader
- audio bootguard v3.1: resolve the ADSP remoteproc BY NAME - the
  remoteproc numbering shifts with no-auto-boot (adsp=remoteproc1 now)
  and the hardcoded remoteproc2 cycled the CDSP, killing audio+sensors

* Fri Dec 11 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.1-1.luma.1
- Modem (M6, session 52): deterministic boot chain replaces the crash-loop
  mechanism (hexagonrpcd-ssc ExecStartPre quiet.sh + late modprobe qrtr-smd
  raced the modem first-instance benign crash ~55-80 s in; with qrtr-smd
  loaded the crash/restart QRTR storm wedges glink and resets the phone).
  luma-modem-bringup.service now waits out that crash window (dmesg poll,
  180 s), then stops modem+CDSP, loads qrtr-smd and restarts the modem;
  the second instance never crashes (observed nura + Luma)
- Modem (M6): nura-parity retry drop-ins: luma-uim-select restarts
  on-failure every 15 s, ModemManager every 30 s (the boot race fix from
  the nura port, .steer STATE.md.bak-2026-11-13)
- Modem (M6): hexagonrpcd-ssc starts After luma-modem-bringup with only
  luma-ssc-layout.sh in ExecStartPre; luma-remoteproc-quiet.sh is removed
- Modem (M6): rmtfs-reatoll is the session-51 rebuilt rmtfs 1.3 with the
  reatoll storage table (static->oppostanvbk, dynamic->oppodycnvbk,
  oem_partion->oppodycnvbk shadow: identity partitions can never be
  rewritten through rmtfs), run with -P -s -v
* Wed Dec 09 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.0-4.luma.1
- ADSP (M2): luma-adsp-start.service starts the ADSP remoteproc in
  sysinit after msm-firmware-loader (kernel honors qcom,no-auto-boot on
  the reatoll ADSP DT node; kills the kernel-init apr_audio_svc race)
- ADSP (M2): the stock qcom_q6v5_pas module is blacklisted
  (luma-pas-blacklist.conf) and replaced by the fork build that honors
  qcom,no-auto-boot (fork commit a92ff64b), loaded by
  luma-pas-module.service Before luma-adsp-start.service; the module
  ships at /etc/luma-modules until it moves to the kernel-modules kit
- Modem (M6): luma-uim-select provisions the primary GW UIM session
  early at boot (the stock SM7125 firmware boots with the SIM app
  detected and no session, like pmOS msm-modem-uim-selection), so
  ModemManager initializes modem0 instead of failing sim-missing;
  rmtfs-reatoll is the rmtfs 1.3 binary patched to serve the Realme
  oppostanvbk partition for the modem /oppo/oem_partion standby-NV
  request (oem_stanvbk does not exist on this device), run writable
  via the rmtfs.service.d drop-in
* Wed Dec 09 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.0-3.luma.1
- Canonical device name is reatoll (one t), matching the kernel kver,
  the kit package names and the UCM paths. The SSC sensors udev rule
  81-ssc-reattoll-sensors.rules is renamed 81-ssc-reatoll-sensors.rules
  (content unchanged). The reattoll spelling survives only in
  already-built artifacts: kit 1.6-1.9 RPM release tags and the ostree
  LocalOverride tag.
* Wed Dec 09 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.0-2.luma.1
- The stereo dual-mic UCM: the Mic device carries both capture chains
  (main ADC1 via SWR ADC0 + NC ADC2/INP3) and the verb is capture-only:
  the playback FE (BE TERT_MI2S_RX) is not wired in the fork DT yet
  and ACP rejects the whole HiFi profile when the Speaker mapping
  cannot probe, so the Speaker device is dropped until the playback
  DPCM path exists. PipeWire now selects the HiFi profile and exposes
  a stereo alsa_input source with both microphones live.
* Tue Dec 08 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.6.0-1.luma.1
- The camera stack at boot, validated on the phone: the
  luma-camera-bringup service powers titan_top, binds the CCI and
  camss drivers and modprobes the six sensor modules (the fixed
  qcom-camss module ships in the kernel-modules kit), the camera
  blacklists leave the bring-up modprobe config, and the libcamera
  simple IPA tuning files for the six sensors ship under
  /etc/libcamera/ipa/simple
- The remoteproc quiet script with the restart shortcut (qrtr_smd
  already loaded after suspend/resume: do not wait for a modem
  crash) and the ADSP remoteproc auto-recovery disabled for s2idle
  survival
* Mon Dec 07 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.5.0-1.luma.1
- The validated UCM HiFi.conf analog mic capture route
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.4.0-1.luma.1
- The SSC sensors boot chain, validated on the phone: stop the modem
  and CDSP remoteprocs before qrtr-smd loads (the known glink smem tx
  crash), rebuild the hexagonrpc layout on the tmpfs, run the sensors
  protection domain server from hexagonrpcd and let iio-sensor-proxy
  self-heal behind it (Restart=always); the ssc-accel and ssc-proximity
  udev types; drop pd-mapper (the in-kernel CONFIG_QCOM_PD_MAPPER=y
  protection domain mapper answers servreg-loc, the userspace daemon
  was shipped without its binary) and the sensorspd unit it replaced
  - The correct libssc accelerometer mount matrix (negate X and Y, keep
  Z) and the greeter gate: gdm wants luma-ssc-sensor-ready, so mutter
  computes panel-orientation-managed with the accelerometer already
  discovered and auto-rotation works from the first shell
* Sun Dec 06 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.3.0-1.luma.1
- reatoll bring-up modprobe blacklist: qrtr_smd (glink smem tx crash)
  and the camera stack stay out of the boot until they are fixed
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.2.0-1.luma.1
- sm8250 audio UCM, ADSP sensor socinfo + registry symlink, the Oplus
  sensor-devinfo softdep, the GPU devfreq floor and the libssc mount
  matrix: the reatoll hardware that must work on the first boot
* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 0.1.0-1.luma.1
- msm-firmware-loader, the FastRPC rule and the remoteproc service
  enablement for the reatoll port