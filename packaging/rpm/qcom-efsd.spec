# SPDX-License-Identifier: BSD-3-Clause

%global use_source_date_epoch_as_buildtime 1

Name:           qcom-efsd
Version:        1.4.9
Release:        1.luma.1%{?dist}
Summary:        Qualcomm modem EFS daemon (EFS2 over DIAG over QRTR)

License:        BSD-3-Clause
URL:            https://github.com/catxeon/qcom-efs-browser
Source0:        qcom-efsd.tar

BuildRequires:  gcc

%description
The small root helper daemon from the qcom-efs-browser project (catxeon,
BSD-3-Clause). It speaks DIAG (the EFS2 subsystem) to the modem over the
QRTR bus and exposes a line-delimited JSON API on the abstract qcom_efsd
socket with an SO_PEERCRED uid check: only the uid passed with -uid may
connect, and the daemon refuses to start without it. The Luma reatoll kit
runs it as luma-efsd.service with -uid 0 for the modem bring-up tooling.

%prep
%autosetup -p1 -n qcom-efsd

%build
# No -ffile-prefix-map/-fdebug-prefix-map here: a relative comp_dir cannot
# be anchored by debugedit, which silently empties the debugsource
# package (this broke the single-command cc build below). debugedit
# already rewrites DWARF paths relative to the build base, so shipped
# debuginfo stays build-path independent.
export CFLAGS="%{build_cflags} -frandom-seed=qcom-efsd-%{version}-%{release}"
cc $CFLAGS -o qcom-efsd src/main.c src/diag.c src/efs2.c src/util.c

%install
install -D -m 0755 qcom-efsd %{buildroot}%{_sbindir}/qcom-efsd

%check
grep -Fq '#define QEFSD_VERSION   "1.4.9"' src/main.c
strings qcom-efsd | grep -Fq 'refusing to start without peer authentication'
strings qcom-efsd | grep -Fq 'qcom-efsd %s listening on @%s for uid %ld'
strings qcom-efsd | grep -Fq 'qcom-efsd %s ready'

%files
%license LICENSE
%{_sbindir}/qcom-efsd

%changelog
* Thu Dec 17 2026 Project Luma <project-luma@localhost> - 1.4.9-1.luma.1
- Package the qcom-efs-browser daemon (v1.4.9) from source for the
  reatoll EFS tooling
