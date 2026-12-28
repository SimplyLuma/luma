# SPDX-License-Identifier: Apache-2.0
# Provisional r13r7-beta1 source registration. Final Beta package versions are
# assigned only after the functional source head is fixed and reviewed.
%global debug_package %{nil}
# Preserve the reviewed helper byte-for-byte; BRP must not rewrite /bin/sh.
%global __brp_mangle_shebangs_exclude ^/bin/sh$

Name:           luma-reatoll-debug
Version:        0.0
Release:        0.1.r13r7beta1%{?dist}
Summary:        DBG-USB-SERIAL-01 development serial for the Realme 6 Pro
License:        Apache-2.0
BuildArch:      noarch
Source0:        reatoll-debug.tar
Requires:       systemd
Requires:       util-linux
Requires:       kernel-modules-luma-reatoll

%description
Registered DBG-USB-SERIAL-01 development components for r13r7-beta1. The
package adds CDC ACM ttyGS0 to the existing NCM configfs gadget and starts the
standard serial getty with automatic root login. The helper requires the
kernel-allocated port_num to be literal 0 and refuses a conflicting ttyGS0; the
configfs instance name alone is not treated as proof. Anyone with physical USB
access can obtain a root shell; this package is not for a public or final
image. SELinux remains enforcing. Removal deletes every file and link in one
reviewable change.

%prep
%setup -q -c -T
tar -xf %{SOURCE0}
test -x root/usr/libexec/luma-reatoll-debug-usb-serial
test -x initramfs/51-reatoll-debug-console.sh
test -f root/usr/lib/systemd/system/luma-reatoll-debug-usb-serial.service
test -f root/usr/lib/systemd/system/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf

%build
# Shell and systemd payload only; nothing is compiled.

%install
cp -a root/. %{buildroot}/
install -d %{buildroot}%{_unitdir}/getty.target.wants
ln -s ../luma-reatoll-debug-usb-serial.service %{buildroot}%{_unitdir}/getty.target.wants/luma-reatoll-debug-usb-serial.service
ln -s ../serial-getty@.service %{buildroot}%{_unitdir}/getty.target.wants/serial-getty@ttyGS0.service
find %{buildroot} -type d -exec chmod 00755 {} +
chmod 0755 %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial
chmod 0644 %{buildroot}%{_unitdir}/luma-reatoll-debug-usb-serial.service
chmod 0644 %{buildroot}%{_unitdir}/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf

%check
set -e
test -x %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial
test "$(stat -c '%a' %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial)" = 755
grep -qF 'DBG-USB-SERIAL-01' %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial
grep -qF 'function_name=acm.GS0' %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial
grep -qF 'port_num=$(cat "$gadget/functions/$function_name/port_num")' %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial
grep -qF '[ "$port_num" = 0 ]' %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial
grep -qF 'ttyGS0 is already allocated by another function' %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial
grep -qF 'network_function=ncm.usb0' %{buildroot}/usr/libexec/luma-reatoll-debug-usb-serial
grep -qF 'Requires=luma-reatoll-debug-usb-serial.service' %{buildroot}%{_unitdir}/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf
grep -qF -- '--autologin root' %{buildroot}%{_unitdir}/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf
test "$(readlink %{buildroot}%{_unitdir}/getty.target.wants/luma-reatoll-debug-usb-serial.service)" = ../luma-reatoll-debug-usb-serial.service
test "$(readlink %{buildroot}%{_unitdir}/getty.target.wants/serial-getty@ttyGS0.service)" = ../serial-getty@.service
test "$(find %{buildroot} -type f | wc -l)" -eq 3
test "$(find %{buildroot} -type l | wc -l)" -eq 2
test ! -e %{buildroot}%{_unitdir}/luma-serial-console.service
if grep -R -n -E '(^|[;[:space:]])insmod([[:space:]]|$)|pmos\.debug-shell|sysrq_always_enabled|selinux=0|enforcing=0' %{buildroot}/usr; then
  exit 1
fi

%files
/usr/libexec/luma-reatoll-debug-usb-serial
%{_unitdir}/luma-reatoll-debug-usb-serial.service
%{_unitdir}/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf
%{_unitdir}/getty.target.wants/luma-reatoll-debug-usb-serial.service
%{_unitdir}/getty.target.wants/serial-getty@ttyGS0.service

%changelog
* Sun Dec 20 2026 Davide Ariel Rossolato <arielrossolato@gmail.com> - 0.0-0.1.r13r7beta1
- Register DBG-USB-SERIAL-01 with configfs/NCM coexistence and autologin root.
- Keep the package version provisional until the functional source freeze.
