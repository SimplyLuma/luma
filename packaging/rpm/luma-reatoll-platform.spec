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
# Source0 is devices/realme/reatoll/platform/ as a tar of usr (scripts,
# units, drop-ins and configs, MIT-licensed, from postmarketOS). The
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
# luma-bt-addr service sets the public address before bluetoothd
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
%global debug_package %{nil}

Name:           luma-reatoll-platform
Version:        0.6.11
Release:        1.luma.1%{?dist}
Summary:        Realme 6 Pro platform services for Luma
License:        MIT AND Apache-2.0
URL:            https://gitlab.com/arielrossolato/luma/-/tree/device/realme-reatoll
Source0:        reatoll-platform.tar
# BuildArch: noarch dropped: kit ships the aarch64 rmtfs-reatoll ELF binary (rpm 6 hard-fails ELF in noarch)
BuildRequires:  systemd-rpm-macros
Requires:       alsa-utils
Requires:       bash
Requires:       bluez
Requires:       device-mapper-libs
Requires:       findutils
Requires:       geoclue2
Requires:       gawk
Requires:       grep
Requires:       hexagonrpcd
Requires:       kmod
Requires:       make-dynpart-mappings
Requires:       qrtr
Requires:       rmtfs
Requires:       systemd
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
the luma-bt-addr service sets the public address before bluetoothd
starts, timeout-hardened so it can never block the boot. The call-audio
chain opens the VoiceMMode1 FE on ModemManager call state with the
verified earpiece and mic mixer recipes, loading the q6voice port
modules and the tfa9874 amplifier at boot. Installed from the Realme 6
Pro device repository as a client-side layer.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -f root/usr/sbin/msm-firmware-loader.sh

%build

%install
cp -a root/. %{buildroot}/
# Enabled by the package itself: a preset applies only on first install,
# and the rmtfs, tqftpserv and hexagonrpcd units come from other
# packages.
install -d %{buildroot}%{_unitdir}/multi-user.target.wants %{buildroot}%{_unitdir}/sysinit.target.wants
for unit in rmtfs tqftpserv hexagonrpcd-adsp-rootpd hexagonrpcd-ssc hexagonrpcd-sdsp msm-firmware-loader-unpack luma-camera-bringup luma-modem-bringup rproc-adsp-recovery-off qcom-gps luma-bt-addr q6voiced luma-audio-amp luma-diag-router luma-efsd; do
  ln -s ../$unit.service %{buildroot}%{_unitdir}/multi-user.target.wants/$unit.service
done
ln -s ../msm-firmware-loader.service %{buildroot}%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
ln -s ../q6voice-modules.service %{buildroot}%{_unitdir}/sysinit.target.wants/q6voice-modules.service
ln -s ../luma-qrtr-smd.service %{buildroot}%{_unitdir}/sysinit.target.wants/luma-qrtr-smd.service
install -d %{buildroot}%{_unitdir}/graphical.target.wants %{buildroot}%{_unitdir}/timers.target.wants
ln -s ../fprintd-heal.timer %{buildroot}%{_unitdir}/timers.target.wants/fprintd-heal.timer
ln -s ../luma-greeter-data-dir.service %{buildroot}%{_unitdir}/graphical.target.wants/luma-greeter-data-dir.service
find %{buildroot} -type d -exec chmod 00755 {} +
find %{buildroot} -type f -exec chmod u+rw,go-w,go+rX {} +
# NM refuses keyfile profiles readable by group/others: force 0600
chmod 0600 %{buildroot}%{_sysconfdir}/NetworkManager/system-connections/luma-mobile.nmconnection

%check
test -x %{buildroot}/usr/sbin/msm-firmware-loader.sh
test -f %{buildroot}%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
grep -q 'DeviceAllow=/dev/goodix_fp rw' %{buildroot}%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
grep -q 'DeviceAllow=/dev/teepriv0 rw' %{buildroot}%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
grep -q 'ReadWritePaths=/var/lib/goodixfp /var/lib/goodixfp-persist /var/lib/goodixfp-misc' %{buildroot}%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
test -f %{buildroot}/usr/lib/modules-load.d/reatoll-fingerprint.conf
grep -q '^goodix_fp_tee$' %{buildroot}/usr/lib/modules-load.d/reatoll-fingerprint.conf
test -f %{buildroot}/usr/lib/tmpfiles.d/reatoll-goodixfp.conf
grep -q '/var/lib/goodixfp ' %{buildroot}/usr/lib/tmpfiles.d/reatoll-goodixfp.conf
test -f %{buildroot}%{_unitdir}/fprintd-heal.service
test -f %{buildroot}%{_unitdir}/fprintd-heal.timer
test -L %{buildroot}%{_unitdir}/timers.target.wants/fprintd-heal.timer
grep -q 'try-restart fprintd.service' %{buildroot}%{_unitdir}/fprintd-heal.service
test ! -e %{buildroot}%{_unitdir}/pd-mapper.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
test -f %{buildroot}%{_unitdir}/hexagonrpcd-adsp-rootpd.service.d/10-msm-firmware-loader.conf
test -f %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/hexagonrpcd-ssc.service
test ! -e %{buildroot}%{_unitdir}/multi-user.target.wants/pd-mapper.service
test ! -e %{buildroot}%{_unitdir}/multi-user.target.wants/hexagonrpcd-adsp-sensorspd.service
grep -q 'After=.*luma-modem-bringup.service' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
! grep -q 'modprobe' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
! grep -q 'remoteproc-quiet' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
grep -q 'luma-ssc-layout.sh' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
grep -q 'ExecStart=/usr/bin/hexagonrpcd' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
! grep -qE 'Requires=.*\.mount|After=.*\.mount' %{buildroot}%{_unitdir}/hexagonrpcd-ssc.service
test -x %{buildroot}/usr/sbin/luma-ssc-layout.sh
test -x %{buildroot}/usr/sbin/luma-audio-bootguard.sh
grep -q 'adsp' %{buildroot}/usr/sbin/luma-audio-bootguard.sh
grep -q 'modprobe qrtr_smd' %{buildroot}/usr/sbin/luma-audio-bootguard.sh
! grep -qE 'remoteproc[0-9]' %{buildroot}/usr/sbin/luma-audio-bootguard.sh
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
test -x %{buildroot}/usr/sbin/rmtfs-reatoll
grep -q oppostanvbk %{buildroot}/usr/sbin/rmtfs-reatoll
grep -q oppodycnvbk %{buildroot}/usr/sbin/rmtfs-reatoll
! grep -q oem_stanvbk %{buildroot}/usr/sbin/rmtfs-reatoll
test -f %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf
grep -q 'rmtfs-reatoll -P -s -v' %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf
# session-52 instrumented rmtfs: oem shadow + RMTFS_OEM_WRITABLE escape hatch
grep -q RMTFS_OEM_WRITABLE %{buildroot}/usr/sbin/rmtfs-reatoll
grep -q 'oem shadow' %{buildroot}/usr/sbin/rmtfs-reatoll
grep -q DISCARDED %{buildroot}/usr/sbin/rmtfs-reatoll
# 0.6.8 oemsyn: dev4 auto-read from the SoC serial + runtime NVBK partition sourcing
grep -aq serial_number %{buildroot}/usr/sbin/rmtfs-reatoll
grep -aq 'dev4=0x%08lx source=%s' %{buildroot}/usr/sbin/rmtfs-reatoll
grep -aq 'partition oppodycnvbk@0x200' %{buildroot}/usr/sbin/rmtfs-reatoll
grep -aq 'partition oppostanvbk@0x200' %{buildroot}/usr/sbin/rmtfs-reatoll
grep -aq /var/lib/rmtfs/oem_dyc_unit.bin %{buildroot}/usr/sbin/rmtfs-reatoll

# DIAG stack (session 52): diag-router + qcom-efsd + send_data client
test -x %{buildroot}/usr/sbin/diag-router
test -x %{buildroot}/usr/sbin/qcom-efsd
test -x %{buildroot}/usr/sbin/send_data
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
# NM gsm data profile (session 53, verified live on [carrier-redacted] LTE)
test -f %{buildroot}%{_sysconfdir}/NetworkManager/system-connections/luma-mobile.nmconnection
grep -q 'type=gsm' %{buildroot}%{_sysconfdir}/NetworkManager/system-connections/luma-mobile.nmconnection
grep -q 'apn=[carrier-redacted]' %{buildroot}%{_sysconfdir}/NetworkManager/system-connections/luma-mobile.nmconnection
grep -q 'autoconnect=true' %{buildroot}%{_sysconfdir}/NetworkManager/system-connections/luma-mobile.nmconnection
test "$(stat -c %a %{buildroot}%{_sysconfdir}/NetworkManager/system-connections/luma-mobile.nmconnection)" = 600

# luma-adsp-start: deferred ADSP boot (M2 apr_audio_svc race fix)

test -x %{buildroot}/usr/sbin/luma-adsp-start.sh
grep -q no-auto-boot %{buildroot}/usr/sbin/luma-adsp-start.sh
test -f %{buildroot}%{_unitdir}/luma-adsp-start.service
grep -q After=msm-firmware-loader.service %{buildroot}%{_unitdir}/luma-adsp-start.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/luma-adsp-start.service
# luma-pas-module: patched qcom_q6v5_pas loader (M2)
test -f %{buildroot}/etc/luma-modules/qcom_q6v5_pas.ko
test -x %{buildroot}/usr/sbin/luma-pas-module.sh
grep -q 'blacklist qcom_q6v5_pas' %{buildroot}/usr/lib/modprobe.d/luma-pas-blacklist.conf
test -f %{buildroot}%{_unitdir}/luma-pas-module.service
grep -q Before=luma-adsp-start.service %{buildroot}%{_unitdir}/luma-pas-module.service
grep -q luma-pas-module.service %{buildroot}%{_unitdir}/luma-adsp-start.service
test -L %{buildroot}%{_unitdir}/sysinit.target.wants/luma-pas-module.service

test -f %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
grep -q 'Restart=always' %{buildroot}%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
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
grep -q '0, 0, 1' %{buildroot}/usr/lib/udev/rules.d/81-libssc-realme-reatoll.rules

test -x %{buildroot}/usr/sbin/luma-camera-bringup.sh
grep -q 'bu64253 qcom-camss' %{buildroot}/usr/sbin/luma-camera-bringup.sh
! grep -q 'insmod' %{buildroot}/usr/sbin/luma-camera-bringup.sh
grep -q 'power/control' %{buildroot}/usr/sbin/luma-camera-bringup.sh
test -f %{buildroot}%{_unitdir}/luma-camera-bringup.service
grep -q 'ExecStart=/usr/sbin/luma-camera-bringup.sh' %{buildroot}%{_unitdir}/luma-camera-bringup.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-camera-bringup.service
test -f %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
grep -q 'remoteproc2/recovery' %{buildroot}%{_unitdir}/rproc-adsp-recovery-off.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/rproc-adsp-recovery-off.service
! grep -q 'blacklist qcom_camss' %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf
! grep -q 'blacklist s5kjn1' %{buildroot}/usr/lib/modprobe.d/reatoll-bringup.conf
for f in imx471 gc8054 s5kgw1 s5k3m5 gc2375h hi846; do
  test -f %{buildroot}/etc/libcamera/ipa/simple/$f.yaml
done
grep -q 'blackLevel' %{buildroot}/etc/libcamera/ipa/simple/imx471.yaml
grep -q 'ccms' %{buildroot}/etc/libcamera/ipa/simple/s5kgw1.yaml

# GNSS (session 54): ADSP LOC via QRTR, nura-parity chain
test -x %{buildroot}/usr/sbin/gnssmon
test -x %{buildroot}/usr/sbin/qraw
test -x %{buildroot}/usr/sbin/nmea-sock
test -x %{buildroot}/usr/sbin/luma-gps.sh
grep -q 'qrtr-lookup' %{buildroot}/usr/sbin/luma-gps.sh
grep -q '01040001000000' %{buildroot}/usr/sbin/luma-gps.sh
grep -q 'gps-nmea.sock' %{buildroot}/usr/sbin/luma-gps.sh
test -f %{buildroot}%{_unitdir}/qcom-gps.service
grep -q 'ExecStart=/usr/sbin/luma-gps.sh' %{buildroot}%{_unitdir}/qcom-gps.service
grep -q 'Restart=always' %{buildroot}%{_unitdir}/qcom-gps.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/qcom-gps.service
test -f %{buildroot}%{_sysconfdir}/geoclue/conf.d/91-luma-gps.conf
grep -q 'nmea-socket=/var/run/gps-nmea.sock' %{buildroot}%{_sysconfdir}/geoclue/conf.d/91-luma-gps.conf
for f in gnssmon.c qraw.c nmea-sock.c; do
  test -f %{buildroot}/usr/share/device-realme-reatoll/gnss/$f
done
grep -q 'socket(42,SOCK_DGRAM,0)' %{buildroot}/usr/share/device-realme-reatoll/gnss/gnssmon.c

# BT (session 49c): WCN3990 unconfigured-controller fix
test -x %{buildroot}/usr/sbin/luma-bt-addr.sh
grep -q 'timeout 5 btmgmt' %{buildroot}/usr/sbin/luma-bt-addr.sh
grep -q 'public-addr 02:00:F6:12:45:11' %{buildroot}/usr/sbin/luma-bt-addr.sh
test -f %{buildroot}%{_unitdir}/luma-bt-addr.service
grep -q 'ExecStart=/usr/sbin/luma-bt-addr.sh' %{buildroot}%{_unitdir}/luma-bt-addr.service
grep -q 'TimeoutStartSec=90' %{buildroot}%{_unitdir}/luma-bt-addr.service
grep -q 'Before=bluetooth.service' %{buildroot}%{_unitdir}/luma-bt-addr.service
test -L %{buildroot}%{_unitdir}/multi-user.target.wants/luma-bt-addr.service

# Call audio (M6, sessions 49/49b): q6voiced + routing + module loader
test -x %{buildroot}/usr/sbin/q6voiced
grep -aq '/usr/sbin/luma-call-audio.sh up' %{buildroot}/usr/sbin/q6voiced
grep -aq '/usr/sbin/luma-call-audio.sh down' %{buildroot}/usr/sbin/q6voiced
! grep -aq '/usr/local' %{buildroot}/usr/sbin/q6voiced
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
! grep -q 'mods-preport' %{buildroot}/usr/sbin/q6voice-modules.sh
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
grep -q '/usr/sbin/luma-call-audio.sh' %{buildroot}/usr/share/device-realme-reatoll/q6voiced/q6voiced.c

%files
%{_unitdir}/fprintd.service.d/50-reatoll-goodixfp.conf
%{_unitdir}/fprintd-heal.service
%{_unitdir}/fprintd-heal.timer
%{_unitdir}/timers.target.wants/fprintd-heal.timer
/usr/lib/modules-load.d/reatoll-fingerprint.conf
/usr/lib/tmpfiles.d/reatoll-goodixfp.conf
/usr/sbin/msm-firmware-loader.sh
/usr/sbin/luma-ssc-layout.sh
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
%{_unitdir}/multi-user.target.wants/rproc-adsp-recovery-off.service
%{_unitdir}/sysinit.target.wants/msm-firmware-loader.service
/usr/lib/udev/rules.d/10-fastrpc.rules
%{_unitdir}/reatoll-gpu-floor.service
%{_unitdir}/multi-user.target.wants/reatoll-gpu-floor.service
/usr/sbin/luma-audio-bootguard.sh
%{_unitdir}/luma-audio-bootguard.service
%{_unitdir}/multi-user.target.wants/luma-audio-bootguard.service
%{_unitdir}/iio-sensor-proxy.service.d/10-reatoll.conf
%{_unitdir}/iio-sensor-proxy.service.d/50-reatoll-boot.conf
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
/usr/sbin/rmtfs-reatoll
%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf

# DIAG stack (session 52): modem DIAG over QRTR + EFS JSON server + client
/usr/sbin/diag-router
/usr/sbin/qcom-efsd
/usr/sbin/send_data
%{_unitdir}/luma-diag-router.service
%{_unitdir}/luma-efsd.service
%{_unitdir}/multi-user.target.wants/luma-diag-router.service
%{_unitdir}/multi-user.target.wants/luma-efsd.service

# PAS module loader orders after rmtfs (was live-only)
%{_unitdir}/luma-pas-module.service.d/30-after-rmtfs.conf
%config(noreplace) %{_sysconfdir}/NetworkManager/system-connections/luma-mobile.nmconnection
# M2: deferred ADSP boot (patched qcom_q6v5_pas honors qcom,no-auto-boot)
/usr/sbin/luma-adsp-start.sh
%{_unitdir}/luma-adsp-start.service
%{_unitdir}/sysinit.target.wants/luma-adsp-start.service
/etc/luma-modules/qcom_q6v5_pas.ko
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
/usr/share/device-realme-reatoll/gnss/gnssmon.c
/usr/share/device-realme-reatoll/gnss/qraw.c
/usr/share/device-realme-reatoll/gnss/nmea-sock.c

# BT (session 49c): WCN3990 public BD address fix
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
%config(noreplace) %{_sysconfdir}/q6voiced.conf
/usr/share/device-realme-reatoll/q6voiced/q6voiced.c

# GUI audio round 4 (kit 0.6.9-4): greeter persistent portal grants
/usr/lib/systemd/user-environment-generators/90-luma-greeter-data-home
/usr/sbin/luma-greeter-data-dir.sh
%{_unitdir}/luma-greeter-data-dir.service
%{_unitdir}/graphical.target.wants/luma-greeter-data-dir.service
%{_sysconfdir}/systemd/user/luma-app-permissions.service.d/10-luma-person-session.conf

%changelog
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
  units sourced from the partitions, modem boot restore OK, IMEI
  [redacted-IMEI] + [carrier-redacted] connected, and the same after a full reboot.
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
  from the d1 source with the kit path /usr/sbin/luma-call-audio.sh; the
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
  address (the nura placeholder 02:00:F6:12:45:11) before bluetoothd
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
