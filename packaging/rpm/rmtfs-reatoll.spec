# SPDX-License-Identifier: BSD-3-Clause

%global use_source_date_epoch_as_buildtime 1

Name:           rmtfs-reatoll
Version:        1.3
Release:        1.luma.1%{?dist}
Summary:        Qualcomm Remote Filesystem Service for the Realme 6 Pro (reatoll)

License:        BSD-3-Clause
URL:            https://github.com/linux-msm/rmtfs/
Source:         %{url}/archive/v%{version}/rmtfs-%{version}.tar.gz
Source1:        10-oppostanvbk.conf
Patch0:         0001-reatoll-oem-nv-shadow.patch
Patch1:         0002-reatoll-oem-partion-synthesis.patch

BuildRequires:  gcc
BuildRequires:  make
BuildRequires:  qrtr-devel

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
The standard modem partitions keep the stock read-write behavior. See
patches/rmtfs/README.md in the source repository for the full read/write
audit.

The package installs /usr/sbin/rmtfs-reatoll plus a drop-in that points the
base rmtfs.service at it; it does not replace the base rmtfs unit.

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
install -D -m 0644 %{SOURCE1} %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf

%check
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
# The shipped unit override: reatoll binary, no -r, no writable escape hatch.
grep -Fqx 'ExecStart=/usr/sbin/rmtfs-reatoll -P -s -v' \
  %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf
if grep -q RMTFS_OEM_WRITABLE %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf; then exit 1; fi
if grep -Eq 'ExecStart=.*[[:space:]]-r([[:space:]]|$)' %{buildroot}%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf; then exit 1; fi

%files
%license LICENSE
%{_sbindir}/rmtfs-reatoll
%{_unitdir}/rmtfs.service.d/10-oppostanvbk.conf

%changelog
* Thu Dec 17 2026 Project Luma <project-luma@localhost> - 1.3-1.luma.1
- Map the Oppo/Realme OEM NV backup partitions (oppodycnvbk, oppostanvbk)
- Serve the identity partitions from a RAM shadow: reads from the copy,
  writes discarded, sync a no-op, no code path writes the block devices
- Synthesize the /oppo/oem_partion iovec response: container units read
  from the partitions at runtime, dev4 from the SoC serial (NV 550
  boot-restore path), image delivered through the normal shared-memory
  path and never written to disk
- Keep the standard modem partitions on the stock read-write behavior
