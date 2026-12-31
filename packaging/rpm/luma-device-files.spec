# SPDX-License-Identifier: Apache-2.0
# My devices: the files of each of a person's devices, on each of them (src/luma-device-files).
%global debug_package %{nil}

Name:           luma-device-files
Version:        0.1.0
Release:        1.luma.2%{?dist}
Summary:        Files of a person's other devices
# luma-device-files, luma-hop-net: Apache-2.0. Crates linked into the binary (Cargo.lock) as in luma-hop.spec; fuser MIT,
# landlock MIT OR Apache-2.0.
License:        Apache-2.0 AND (MIT OR Apache-2.0) AND MIT AND BSD-3-Clause AND ISC AND MPL-2.0 AND Unicode-3.0 AND (Unlicense OR MIT) AND (BSD-2-Clause OR Apache-2.0 OR MIT)
URL:            https://github.com/SimplyLuma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-device-files-source.sh: the crate with every dependency vendored against Cargo.lock, and luma-hop-net beside it.
Source0:        luma-device-files.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  systemd-rpm-macros
Requires:       fuse3
Requires:       acl
Requires:       libsecret
Requires:       polkit
# Who the account's devices are.
Requires:       luma-connect-sync >= 0.2.1-1.luma.59
# The password, the first time a device opens this one (op=check).
Requires:       luma-hop-auth >= 0.1.0-1.luma.6

%description
Shows the files of a person's other devices in Filer and in every app, and,
once that is turned on, this computer's files there. Files go straight
between the devices. Nothing runs while it is off and not in use.

%prep
%autosetup -n luma-device-files

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked

%install
strip target/release/luma-device-files
install -D -m 2755 target/release/luma-device-files %{buildroot}%{_libexecdir}/luma-device-files
install -D -m 0755 data/luma-device-files-place %{buildroot}%{_libexecdir}/luma-device-files-place
install -D -m 0644 -t %{buildroot}%{_userunitdir} data/luma-device-files.service data/luma-device-files-on.service
install -D -m 0644 data/85-luma-device-files.preset %{buildroot}%{_userpresetdir}/85-luma-device-files.preset
install -D -m 0644 data/10-luma-device-files.conf %{buildroot}%{_unitdir}/user@.service.d/10-luma-device-files.conf
install -D -m 0644 data/luma-device-files.sysusers %{buildroot}%{_sysusersdir}/luma-device-files.conf
install -D -m 0644 data/org.projectluma.Files1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Files1.service
install -D -m 0644 data/org.projectluma.files.policy %{buildroot}%{_datadir}/polkit-1/actions/org.projectluma.files.policy
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
[ "$(find licenses/vendor -type f | wc -l)" -gt 50 ] || { echo "vendored licence files are missing" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
cargo test --release --offline --locked

%post
%systemd_user_post luma-device-files-on.service

%preun
%systemd_user_preun luma-device-files-on.service

%files
%license LICENSE.md licenses
%attr(2755,root,luma-device-files) %{_libexecdir}/luma-device-files
%{_libexecdir}/luma-device-files-place
%{_userunitdir}/luma-device-files.service
%{_userunitdir}/luma-device-files-on.service
%{_userpresetdir}/85-luma-device-files.preset
%{_unitdir}/user@.service.d/10-luma-device-files.conf
%{_sysusersdir}/luma-device-files.conf
%{_datadir}/dbus-1/services/org.projectluma.Files1.service
%{_datadir}/polkit-1/actions/org.projectluma.files.policy

%changelog
* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First package
