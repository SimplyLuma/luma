# SPDX-License-Identifier: BSD-3-Clause

%global use_source_date_epoch_as_buildtime 1

Name:           diag
Version:        0
Release:        0.1.20260709git23c12c1%{?dist}
Summary:        Qualcomm DIAG router and raw-packet client

License:        BSD-3-Clause
URL:            https://github.com/andersson/diag
Source0:        diag.tar

BuildRequires:  gcc
BuildRequires:  make
BuildRequires:  qrtr-devel
BuildRequires:  systemd-devel

%description
DIAG implements routing of diagnostics-related messages between the host
and various subsystems (Bjorn Andersson / Linaro, BSD-3-Clause). This
Project Luma build produces the diag-router, which bridges the modem DIAG
service over QRTR, and the send_data raw-packet client that talks to the
router over the abstract diag socket.

%prep
%autosetup -p1 -n diag

%build
# No -ffile-prefix-map/-fdebug-prefix-map here: a relative comp_dir cannot
# be anchored by debugedit, which silently empties the debugsource
# package. debugedit already rewrites DWARF paths relative to the build
# base, so shipped debuginfo stays build-path independent.
export CFLAGS="%{build_cflags} -frandom-seed=diag-%{release}"
%make_build HAVE_LIBUDEV=1 HAVE_LIBQRTR=1

%install
install -D -m 0755 diag-router %{buildroot}%{_sbindir}/diag-router
install -D -m 0755 send_data %{buildroot}%{_sbindir}/send_data

%check
strings diag-router | grep -Fqx 'usage: diag [-hsu]'
strings diag-router | grep -Fqx 'qrtr_publish'
strings send_data | grep -Fq 'diag'
test -s diag-router && test -s send_data
# H4/QRTR regression: the published dci_cmd_fd socket must be polled so its
# queue drains; run the synthetic-socket unit tests (needs qrtr-devel headers,
# already a BuildRequires).
./tests/run-tests.sh

%files
%license LICENSE
%{_sbindir}/diag-router
%{_sbindir}/send_data

%changelog
* Thu Dec 24 2026 Luma OS reatoll editors - 0-@RELEASE@
- H4/QRTR: poll the published dci_cmd_fd socket in peripheral-qrtr.c so the
  DCI service queue drains (it was published but never read, filling the
  queue until every kernel nameservice notification send failed with
  -ENOSPC). Adds synthetic-socket unit tests (tests/test_dci_drain.c) wired
  into %check via tests/run-tests.sh. Upstream snapshot unchanged otherwise.
* Thu Dec 17 2026 Project Luma <project-luma@localhost> - 0-0.1.20260709git23c12c1
- Package the andersson/diag router and raw-packet client from source
  (upstream snapshot 23c12c1, 2026-07-09) for the reatoll DIAG bridge
