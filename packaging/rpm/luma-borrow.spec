# SPDX-License-Identifier: Apache-2.0
# A window of one of a person's computers, shown and used on another (docs/borrow).
%global debug_package %{nil}

Name:           luma-borrow
Version:        0.1.0
Release:        1.luma.2%{?dist}
Summary:        Windows of one computer on another
# luma-borrow, luma-hop-net: Apache-2.0. Crates linked into the binaries (Cargo.lock) as in luma-hop.spec, without
# attohttpc's TLS; png, fdeflate, miniz_oxide and flate2 are MIT OR Apache-2.0 (OR Zlib).
License:        Apache-2.0 AND (MIT OR Apache-2.0) AND MIT AND BSD-3-Clause AND ISC AND MPL-2.0 AND Unicode-3.0 AND (Unlicense OR MIT) AND (BSD-2-Clause OR Apache-2.0 OR MIT)
URL:            https://github.com/SimplyLuma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-borrow-source.sh: the sources with every crate vendored against Cargo.lock.
Source0:        luma-borrow.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  meson >= 1.3
BuildRequires:  ninja-build
BuildRequires:  systemd-rpm-macros
BuildRequires:  pkgconfig(libseccomp)
BuildRequires:  pkgconfig(libturbojpeg) >= 3.0
BuildRequires:  pkgconfig(libzstd)
BuildRequires:  pkgconfig(wayland-client) >= 1.23
BuildRequires:  pkgconfig(wayland-protocols) >= 1.43
BuildRequires:  pkgconfig(wayland-scanner)
BuildRequires:  pkgconfig(xkbcommon)
# Named too, so that an image without one of them is found when the packages are chosen.
Requires:       libseccomp%{?_isa}
Requires:       turbojpeg%{?_isa}
Requires:       libzstd%{?_isa}
Requires:       libsecret
Requires:       glib2
# Who the account's devices are.
Requires:       luma-connect-sync
# The password, once for each pair of devices (op=check).
Requires:       luma-hop-auth

%description
luma-borrowd shows a window that runs on one of a person's computers on
another one: there it is a window like every other, and it goes back whenever
the person likes. Both computers run the same service, and only while somebody
uses it.

%prep
%autosetup -n luma-borrow

%build
export CARGO_HOME=$PWD/.cargo-home
(cd src/luma-borrow/daemon && cargo build --release --offline --locked)
cd src/luma-borrow
%meson
%meson_build

%install
r=src/luma-borrow/daemon/target/release
# rpmbuild's flags for Rust keep the debug data (100 MB), and there is no debug package.
strip $r/luma-borrowd $r/luma-borrow-picture
install -D -m 2755 $r/luma-borrowd %{buildroot}%{_libexecdir}/luma-borrowd
install -D -m 0755 $r/luma-borrow-picture %{buildroot}%{_libexecdir}/luma-borrow-picture
(cd src/luma-borrow && %meson_install)
d=src/luma-borrow/data
install -D -m 0644 $d/luma-borrowd.service %{buildroot}%{_userunitdir}/luma-borrowd.service
install -D -m 0644 $d/luma-borrow-login.service %{buildroot}%{_userunitdir}/luma-borrow-login.service
install -D -m 0644 $d/85-luma-borrow.preset %{buildroot}%{_userpresetdir}/85-luma-borrow.preset
install -D -m 0644 $d/org.projectluma.Borrow1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Borrow1.service
install -D -m 0644 $d/luma-borrow.sysusers %{buildroot}%{_sysusersdir}/luma-borrow.conf
install -D -m 0644 src/luma-borrow/dbus/org.projectluma.Borrow1.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.Borrow1.xml
(cd src/luma-borrow/daemon/vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../../../../licenses/vendor/$file"; done)
[ "$(find licenses/vendor -type f | wc -l)" -gt 50 ] || { echo "vendored licence files are missing" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
(cd src/luma-borrow/daemon && cargo test --release --offline --locked)
cd src/luma-borrow
%meson_test

%post
systemctl --no-reload --global preset luma-borrow-login.service >/dev/null 2>&1 || :

%files
%license LICENSE.md licenses
%doc docs/borrow
%attr(2755,root,luma-borrow) %{_libexecdir}/luma-borrowd
%{_libexecdir}/luma-borrow-view
%{_libexecdir}/luma-borrow-picture
%{_userunitdir}/luma-borrowd.service
%{_userunitdir}/luma-borrow-login.service
%{_userpresetdir}/85-luma-borrow.preset
%{_datadir}/dbus-1/services/org.projectluma.Borrow1.service
%{_sysusersdir}/luma-borrow.conf
%{_datadir}/dbus-1/interfaces/org.projectluma.Borrow1.xml

%changelog
* Fri Dec 25 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First package
