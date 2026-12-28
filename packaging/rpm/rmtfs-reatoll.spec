# SPDX-License-Identifier: BSD-3-Clause

%global use_source_date_epoch_as_buildtime 1

Name:           rmtfs-reatoll
Version:        1.3
Release:        2.luma.1%{?dist}
Summary:        Qualcomm Remote Filesystem Service for the Realme 6 Pro (reatoll)

License:        BSD-3-Clause AND Apache-2.0
URL:            https://github.com/linux-msm/rmtfs/
Source:         %{url}/archive/v%{version}/rmtfs-%{version}.tar.gz
Source1:        10-oppostanvbk.conf
Source2:        luma-rmtfs-migrate-stale
Patch0:         0001-reatoll-oem-nv-shadow.patch
Patch1:         0002-reatoll-oem-partion-synthesis.patch

BuildRequires:  gcc
BuildRequires:  make
BuildRequires:  python3
BuildRequires:  qrtr-devel

Requires:       python3
Requires:       qrtr
Requires:       rmtfs

%description
Qualcomm Remote Filesystem Service Implementation, adapted for the Realme 6
Pro (SM7125). This Project Luma build maps the Oppo/Realme OEM NV backup
partitions (oppodycnvbk, oppostanvbk) and serves them from a RAM shadow so
the modem can read its identity backups but never rewrite them, and it
synthesizes the /oppo/oem_partion iovec response the stock firmware expects
(the container units are read at runtime from the real partitions, and the
dev4 id comes from the SoC serial, exactly like the Android rmt_storage).
All partition backing is read-only under the shipped `-r`; modem writes are
RAM-shadowed and do not persist. Identity synthesis remains isolated in
Patch1 for explicit maintainer hand review; no production acceptance is
claimed. See patches/rmtfs/README.md and patches/rmtfs/reatoll/REVIEW.md.

The package installs rmtfs-reatoll at %{_sbindir} (Fedora 44: /usr/bin)
plus a drop-in that points the base rmtfs.service at the validated
/usr/sbin/rmtfs-reatoll alias; it does not replace the base rmtfs unit.
The target must provide the usual usr-merge /usr/sbin -> bin symlink.

%prep
%autosetup -p1 -n rmtfs-%{version}

%build
# No -ffile-prefix-map/-fdebug-prefix-map here: a relative comp_dir cannot
# be anchored by debugedit, which silently empties the debugsource
# package. debugedit already rewrites DWARF paths relative to the build
# base, so shipped debuginfo stays build-path independent.
export CFLAGS="%{build_cflags} -frandom-seed=rmtfs-reatoll-%{version}-%{release}"
%make_build

%install
install -D -m 0755 rmtfs %{buildroot}%{_sbindir}/rmtfs-reatoll
install -D -m 0755 %{SOURCE2} %{buildroot}%{_sbindir}/luma-rmtfs-migrate-stale
install -D -m 0644 %{SOURCE1} %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf

%check
set -e
# The reatoll partition map: Oppo/Realme labels, RAM-shadowed, oem_partion
# mapped to the dynamic NV block and answered with the synthesized image.
grep -Fq '"/oem/nvbk/static", "oppostanvbk", "oppostanvbk", 1' storage.c
grep -Fq '"/oem/nvbk/dynamic", "oppodycnvbk", "oppodycnvbk", 1' storage.c
grep -Fq '"/oppo/oem_partion", "oppodycnvbk", "oppodycnvbk", 1, 1' storage.c
if grep -q oem_stanvbk storage.c; then exit 1; fi
if grep -q oem_dycnvbk storage.c; then exit 1; fi
# The identity partitions are never written: shadowed opens keep no fd,
# writes stay in the RAM buffer and sync is a no-op.
grep -Fq 'if (!storage_read_only && (!part->shadow || oem_writable)) {' storage.c
grep -Fq 'int storage_is_oem_syn(const struct rmtfd *rmtfd)' storage.c
strings rmtfs | grep -Fqx '/sys/devices/soc0/serial_number'
strings rmtfs | grep -Fq 'DISCARDED (shadow)'
strings rmtfs | grep -Fqx -- 'RMTFS_OEM_WRITABLE'
# The synthesis reads the container units from the partitions at 0x200.
strings rmtfs | grep -Fq 'partition oppodycnvbk@0x200'
strings rmtfs | grep -Fq 'partition oppostanvbk@0x200'
strings rmtfs | grep -Fq '/var/lib/rmtfs/oem_dyc_unit.bin'
strings rmtfs | grep -Fq '/var/lib/rmtfs/oem_sta_unit.bin'
# The shipped unit override: every partition read-only, no writable mode.
# Fedora 44 may install the binary in /usr/bin; /usr/sbin is the validated
# target usr-merge alias, not a second payload copy.
test -x %{buildroot}%{_sbindir}/rmtfs-reatoll
grep -q '^ExecStart=$' %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf
grep -Fqx 'ExecStart=/usr/sbin/rmtfs-reatoll -r -P -s -v' \
  %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf
test "$(grep -c '^ExecStart=/usr/sbin/rmtfs-reatoll ' %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf)" -eq 1
if grep -q RMTFS_OEM_WRITABLE %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf; then exit 1; fi
if grep -Eq 'ExecStart=.*[[:space:]]-W([[:space:]]|$)' %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf; then exit 1; fi
# The package-owned migration is executable and must select no payload path.
test -x %{buildroot}%{_sbindir}/luma-rmtfs-migrate-stale
migration_dry_run=$(mktemp)
%{buildroot}%{_sbindir}/luma-rmtfs-migrate-stale --root %{buildroot} --dry-run >"$migration_dry_run"
if grep -q '^would back up and remove /' "$migration_dry_run"; then
  printf 'rmtfs migration allow-list overlaps the RPM payload\n' >&2
  cat "$migration_dry_run" >&2
  rm -f "$migration_dry_run"
  exit 1
fi
rm -f "$migration_dry_run"
# Derived identity values and local input paths must not be logged.
if strings rmtfs | grep -Fq 'dev4=0x%'; then exit 1; fi
if strings rmtfs | grep -Fq 'dyc source: env %s'; then exit 1; fi
if strings rmtfs | grep -Fq 'sta source: env %s'; then exit 1; fi
# RO-/var safety: the post-install scriptlet must not invoke the migration
# helper (which writes to /var/lib/luma-reatoll-migration) or any other /var
# path. rpm-ostree mounts /var read-only in the scriptlet sandbox (Errno 30).
# Comment lines (starting with #) are excluded from both checks.
# The section tag is built dynamically so the literal string does not appear
# in this %check section (device tests split the spec on it).
spec_file=%{SPECFILE}
if [ -n "$spec_file" ] && [ -f "$spec_file" ]; then
  pct=%
  post_tag="${pct}post"
  post_body=$(awk -v tag="$post_tag" '$0 == tag {flag=1;next} /^%%[a-z]/{if(flag)flag=0} flag' "$spec_file")
  post_code=$(printf '%s' "$post_body" | grep -v '^#')
  if printf '%s' "$post_code" | grep -q 'luma-rmtfs-migrate-stale'; then
    printf 'rmtfs-reatoll: post scriptlet must not invoke luma-rmtfs-migrate-stale (RO-/var sandbox)\n' >&2
    exit 1
  fi
  if printf '%s' "$post_code" | grep -Eq '/var/(lib|tmp|cache)'; then
    printf 'rmtfs-reatoll: post scriptlet must not write to /var (RO-/var sandbox)\n' >&2
    exit 1
  fi
fi

%post
# The stale /etc rmtfs override migration is NOT performed here. rpm-ostree
# runs scriptlets in a sandbox where /var is read-only, so the verified
# backup root /var/lib/luma-reatoll-migration/rmtfs cannot be created
# (Errno 30, EROFS) and the whole deployment aborts. The migration now runs
# as a first-boot oneshot: luma-reatoll-etc-cleanup.service (shipped by
# luma-reatoll-platform) invokes this package's luma-rmtfs-migrate-stale
# at boot time, when /var is fully writable. The script stays packaged.
# Staging must verify /etc merge persistence and /var backup survival; see
# docs/devices/reatoll/FIXES.md before claiming durable migration.
if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload || printf 'rmtfs-reatoll: daemon-reload deferred until reboot\n' >&2
fi

%files
%license LICENSE
%{_sbindir}/rmtfs-reatoll
%{_sbindir}/luma-rmtfs-migrate-stale
%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf

%changelog
* Fri Dec 26 2026 Luma OS reatoll editors - 1.3-2.luma.1
- Remove the unconditional %%post call to luma-rmtfs-migrate-stale. rpm-ostree
  runs scriptlets in a sandbox where /var is read-only, so the migration's
  backup root /var/lib/luma-reatoll-migration/rmtfs cannot be created
  (Errno 30, EROFS) and the whole deployment aborted (0.7.1-10 platform
  abort, Dec 25 staging F1). The migration now runs as a first-boot oneshot:
  luma-reatoll-etc-cleanup.service (shipped by luma-reatoll-platform)
  invokes luma-rmtfs-migrate-stale at boot time, when /var is writable.
  The helper stays packaged; %%post keeps only systemctl daemon-reload.
  %%check now rejects any %%post reference to the migration helper or /var.
* Thu Dec 24 2026 Luma OS reatoll editors - 1.3-@RELEASE@
- Add a package-owned, two-phase backed-up migration for the two known
  unowned /etc rmtfs override paths; unrelated administrator files are not
  touched and a backup failure removes nothing. The original Python helper
  is Apache-2.0, hence the combined License expression.
- Keep every partition read-only with the shipped -r command and make the
  spec checks fail on regressions or writable mode.
- Remove numeric serial, derived dev4 and local-input-path log disclosures.
- Document the identity review boundary; maintainer hand review and
  SIM-present persistence validation remain external requirements.


* Thu Dec 17 2026 Project Luma <project-luma@localhost> - 1.3-1.luma.1
- Map the Oppo/Realme OEM NV backup partitions (oppodycnvbk, oppostanvbk)
- Serve the identity partitions from a RAM shadow: reads from the copy,
  writes discarded, sync a no-op, no code path writes the block devices
- Synthesize the /oppo/oem_partion iovec response: container units read
  from the partitions at runtime, dev4 from the SoC serial (NV 550
  boot-restore path), image delivered through the normal shared-memory
  path and never written to disk
- Keep the standard modem partitions on the stock read-write behavior
