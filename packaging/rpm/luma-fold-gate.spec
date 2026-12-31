# SPDX-License-Identifier: Apache-2.0

Name:           luma-fold-gate
Version:        0.2.0
Release:        1.luma.1%{?dist}
Summary:        The hinge of a foldable: posture, and touch only on the side in use
License:        Apache-2.0
URL:            https://simplyluma.com
Source0:        luma-fold-gate.tar.gz
Source1:        LICENSE.md

BuildArch:      noarch
BuildRequires:  libgudev
BuildRequires:  meson >= 1.3
BuildRequires:  ninja-build
BuildRequires:  python3-devel >= 3.11
BuildRequires:  python3-gobject-base
BuildRequires:  systemd-rpm-macros
Requires:       libgudev
Requires:       python3 >= 3.11
Requires:       python3-gobject-base
Requires:       systemd

%description
Follows the hinge of a foldable, which reports as a lid switch. The touchscreen
facing away from the person is inhibited in the kernel, and the posture is
written to /run/luma/posture for the Shell and the shell-state service. udev
starts it on devices whose rules name a hinge and nowhere else.

%prep
%autosetup -n luma-fold-gate
cp %{SOURCE1} LICENSE.md

%build
%meson
%meson_build

%install
%meson_install

%check
PYTHONPATH=$PWD %{python3} -m unittest discover -s tests -p "test_*.py" -v
grep -Fq 'HandleLidSwitch=ignore' %{buildroot}%{_prefix}/lib/systemd/logind.conf.d/50-luma-fold-gate.conf
grep -Fq 'luma-fold-gate.service' %{buildroot}%{_udevrulesdir}/71-luma-fold-gate.rules

%files
%license LICENSE.md
%{_libexecdir}/luma-fold-gate
%{python3_sitelib}/luma_fold_gate/
%{_unitdir}/luma-fold-gate.service
%{_udevrulesdir}/71-luma-fold-gate.rules
%{_prefix}/lib/systemd/logind.conf.d/50-luma-fold-gate.conf

%changelog
* Wed Dec 30 2026 Project Luma <maintainers@projectluma.org> - 0.2.0-1.luma.1
- The hinge selects the touchscreen facing the person and writes the posture;
  the Shell switches the panels; udev starts the service
