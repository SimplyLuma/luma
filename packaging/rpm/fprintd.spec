# SPDX-License-Identifier: Apache-2.0
# Official fprintd 1.94.4, built for the reatoll device kit for use at
# runtime with the reatoll libfprint goodixqsee driver. The D-Bus service is
# what GNOME, the greeter and PAM talk to for fingerprint
# enrollment/authentication.
# The archived phone 1.2 RPM had base name "fprintd" although its embedded
# metadata still said fprintd-reatoll/reatoll1. This recipe now uses the
# exact base names required by device.toml and splits the PAM module into
# its own fprintd-pam subpackage; byte identity with the old phone RPM is
# not claimed.
%global use_source_date_epoch_as_buildtime 1
Name:           fprintd
Version:        1.94.4
Release:        1.luma.reatoll1.8%{?dist}
Summary:        D-Bus service for fingerprint reader access, reatoll build
License:        GPL-2.0-or-later
URL:            https://gitlab.freedesktop.org/libfprint/fprintd
Source0:        https://gitlab.freedesktop.org/libfprint/fprintd/-/archive/v%{version}/fprintd-v%{version}.tar.gz
Patch0:         0001-idempotent-same-sender-reclaim-and-disconnect-release.patch
Provides:       fprintd-reatoll = %{version}-%{release}
Obsoletes:      fprintd-reatoll <= %{version}-%{release}

BuildRequires:  dbus-devel
BuildRequires:  gcc
BuildRequires:  glib2-devel
BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  pam-devel
BuildRequires:  pkgconfig(libfprint-2) >= 1.94.9
BuildRequires:  polkit-devel
BuildRequires:  systemd-devel

Requires:       libfprint >= 1.94.9-1.luma.reatoll10
Requires:       polkit
Requires:       systemd
# Optional convenience only: weak deps may be disabled. The supported device
# repository flow replaces fprintd and fprintd-pam together; the PAM subpackage's
# exact Requires below rejects a mismatched daemon.
Recommends:     fprintd-pam = %{version}-%{release}

%description
Official fprintd, the fingerprint D-Bus service, built for the reatoll
device kit for use with the libfprint goodixqsee driver at runtime. The
base fprintd name matches device.toml and rpm-ostree override replace; the
old fprintd-reatoll name is provided and obsoleted for migration. The
supported flow jointly replaces libfprint, fprintd and fprintd-pam from the
device repository. Do not override the daemon alone: fprintd-pam requires the
exact daemon EVR, and the daemon's Recommends is weak and may be disabled.

%package -n fprintd-pam
Summary:        PAM module for the fprintd fingerprint D-Bus service
License:        GPL-2.0-or-later
Requires:       fprintd = %{version}-%{release}

%description -n fprintd-pam
The pam_fprintd.so module for the reatoll fprintd build. This separate
base-name subpackage matches device.toml instead of hiding the module in
the daemon package or shipping a stub.

%prep
%setup -q -n fprintd-v%{version}
%patch -P 0 -p1

%build
%meson -Dman=false -Dgtk_doc=false -Dpam=true -Dsystemd=true
%meson_build

%install
set -e
%meson_install
find %{buildroot} -type f -o -type l | sed 's|^%{buildroot}||' > filelist.txt
pam_path=%{_libdir}/security/pam_fprintd.so
grep -v -F -x "$pam_path" filelist.txt > filelist-main.txt
grep -F -x "$pam_path" filelist.txt > filelist-pam.txt
test -s filelist-main.txt
test "$(wc -l < filelist-pam.txt)" -eq 1

%check
set -e
grep -q fprintd.service filelist-main.txt
grep -q pam_fprintd.so filelist-pam.txt
test -f %{buildroot}%{_unitdir}/fprintd.service
test -f %{buildroot}%{_libdir}/security/pam_fprintd.so
if grep -q pam_fprintd.so filelist-main.txt; then exit 1; fi
test "$(wc -l < filelist-pam.txt)" -eq 1

%files -f filelist-main.txt

%files -n fprintd-pam -f filelist-pam.txt

%changelog
* Sun Dec 27 2026 Luma OS reatoll editors - 1.94.4-1.luma.reatoll1.8
- W2 Helium blueprint wave: re-requires libfprint reatoll10 (double-1014
  cold-boot fix, rsp_fid false-fail removal, failed-save orphan rollback,
  empty-registry purge default ON, GAP-9/1015 wire parity, supplicant
  fs_rsp cmd echo + gpfs write high-water-mark logging + read_mask).
  No fprintd source change; the reatoll1.6 same-sender re-Claim
  short-circuit is unchanged.

* Sat Dec 26 2026 Luma OS reatoll editors - 1.94.4-1.luma.reatoll1.7
- R4 Wave: re-requires libfprint reatoll9 (R4 TA-verify-gaps blueprint:
  memory-safety fixes, stock-exact 1010/1013/1016 wire geometry, 1000
  retry loop, verified dead-code removal). No fprintd source change;
  the reatoll1.6 same-sender re-Claim short-circuit is unchanged.

* Sat Dec 26 2026 Luma OS reatoll editors - 1.94.4-1.luma.reatoll1.6
- R3-Fix-3 Wave: fix the same-sender re-Claim path in Patch0. The
  reatoll1.5 idempotent check in _fprint_device_check_claimed() returned
  TRUE for same-sender re-Claim, but fprint_device_claim() still called
  fp_device_open(), which failed with "device already opened" and whose
  dev_open_cb error path wiped the existing session via
  session_data_set_new(priv, NULL, NULL). Add a short-circuit in
  fprint_device_claim() BEFORE fp_device_open(): if a session already
  exists from the exact same D-Bus sender AND same user, no action is
  running (ACTION_NONE), and the device is already open
  (fp_device_is_open), complete the D-Bus Claim immediately via
  fprint_dbus_device_complete_claim(). Different senders are still
  strictly rejected with ALREADY_IN_USE; same sender with a different
  user, a running action, or a not-open device fails cleanly without
  touching the existing session. Requires libfprint reatoll8.

* Sat Dec 26 2026 Luma OS reatoll editors - 1.94.4-1.luma.reatoll1.5
- R3-Fix-2 Wave: add Patch0 (idempotent same-sender re-Claim +
  disconnect-class auto-release) fixing the "enroll-disconnected ->
  re-Claim -> AlreadyInUse" self-lock. Requires libfprint reatoll8
  (whose guard refusals now use FP_DEVICE_ERROR_GENERAL ->
  enroll-unknown-error, no re-claim storm).

* Thu Dec 24 2026 Luma OS reatoll editors - 1.94.4-1.luma.reatoll1.4
- Unified beta2 merge: keep the remediated PAM-split recipe under the
  base-name spec file (agent convention), adopt the explicit runtime
  requirement on the goodix-enabled libfprint build, and sort above the
  never-deployed agent reatoll1.3.

* Thu Dec 24 2026 Luma OS reatoll editors - 1.94.4-@RELEASE@
- Use the exact base package name fprintd required by device.toml and
  provide/obsolete fprintd-reatoll only as a migration alias.
- Split pam_fprintd.so into a real fprintd-pam subpackage with its own
  payload list and %%check pins; do not ship a stub or rely on Provides.
- Add an exact-EVR fprintd-pam recommendation as an optional convenience only;
  weak dependencies may be disabled. The supported device-repository flow
  jointly replaces daemon and PAM, and PAM's exact Requires rejects a
  mismatched daemon rather than claiming that Recommends prevents partial
  installs.

* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.4-1.luma.reatoll1.2
- Publish the official v1.94.4 source recipe and document the archived
  phone RPM header/name anomaly. The clean build is verified by its
  payload checks; byte identity with the old build host is not claimed.

* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.4-1.luma.reatoll1
- Built into the reatoll device kit against the goodixqsee libfprint
