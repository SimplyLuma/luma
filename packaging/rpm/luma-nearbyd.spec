# SPDX-License-Identifier: Apache-2.0
# luma-nearbyd (ADR-059, ADR-060): nearby trust, discovery and QUIC sessions,
# the service behind Nearby sharing and Beam.
%global debug_package %{nil}

Name:           luma-nearbyd
Version:        0.1.0
Release:        1.luma.5.p5%{?dist}
Summary:        Nearby trust, discovery and sessions for Nearby sharing and Beam
# luma-nearbyd: Apache-2.0. Crates linked into the binary (Cargo.lock): mostly
# MIT OR Apache-2.0; ring Apache-2.0 AND ISC; rustls-webpki and untrusted ISC;
# curve25519-dalek, subtle and ed25519 helpers BSD-3-Clause; unicode-ident with
# Unicode-3.0; memchr Unlicense OR MIT; rustix and linux-raw-sys with
# LLVM-exception; zerocopy BSD-2-Clause OR Apache-2.0 OR MIT.
License:        Apache-2.0 AND (MIT OR Apache-2.0) AND MIT AND BSD-3-Clause AND ISC AND Unicode-3.0 AND (Unlicense OR MIT) AND (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT) AND (BSD-2-Clause OR Apache-2.0 OR MIT) AND (MIT OR Apache-2.0 OR Zlib) AND (Apache-2.0 OR ISC OR MIT) AND (MIT OR Apache-2.0 OR LGPL-2.1-or-later)
URL:            https://gitlab.com/simplyluma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-nearbyd-source.sh: the crate with every dependency
# vendored against Cargo.lock, so the build needs no network.
Source0:        luma-nearbyd.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  systemd-rpm-macros
# %%check runs two daemons on private session buses.
BuildRequires:  dbus-daemon
# DNS-SD on the LAN.
Requires:       avahi
# My devices come from offers in Luma Connect Sync.
Recommends:     luma-connect-sync
Recommends:     bluez
# /usr/libexec/luma-beam-engine: capture, encode, decode and render for Beam casts.
Recommends:     luma-beam

%description
The luma-nearbyd session service (ADR-059, ADR-060). It keeps this device's
transport key and the keys of the person's devices and saved devices, enforces
the reach setting, advertises rotating keyed tokens over DNS-SD
(_luma-nearby._udp), pairs strangers with a six-digit code over SPAKE2, and runs
QUIC sessions authenticated with TLS 1.3 raw public keys. It serves
org.projectluma.Nearby1 and org.projectluma.Beam1 (screens merged from route
plug-ins, casting sessions, receiver approvals) on the session bus; luma-nearby
is its command line.

%prep
%autosetup -n luma-nearbyd

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked

%install
install -D -m 0755 target/release/luma-nearbyd %{buildroot}%{_libexecdir}/luma-nearbyd
install -d %{buildroot}%{_bindir}
ln -s ../libexec/luma-nearbyd %{buildroot}%{_bindir}/luma-nearby
install -D -m 0644 data/luma-nearbyd.service %{buildroot}%{_userunitdir}/luma-nearbyd.service
install -D -m 0644 data/85-luma-nearbyd.preset %{buildroot}%{_userpresetdir}/85-luma-nearbyd.preset
install -D -m 0644 data/org.projectluma.Nearby1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Nearby1.service
install -D -m 0644 data/org.projectluma.Beam1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Beam1.service
for xml in data/dbus/*.xml; do
  install -D -m 0644 "$xml" %{buildroot}%{_datadir}/dbus-1/interfaces/$(basename "$xml")
done
install -d %{buildroot}%{_datadir}/luma-nearbyd/routes
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 50 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
# Unit tests, the two-daemon loopback test (find, pair, reconnect) and the Beam route-host test. "0 passed"
# from a runner that reached nothing is a failure.
cargo test --release --offline --locked 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
failed=$(grep -c '^test result: FAILED' cargo-test.log || true)
[ "$failed" -eq 0 ] && [ "$passed" -ge 22 ] || { echo "cargo test: $passed passed, $failed failed runs; expected at least 22" >&2; exit 1; }
# Without a session bus the client fails with an error, not a panic or a hang.
rc=0
env -u DBUS_SESSION_BUS_ADDRESS XDG_RUNTIME_DIR=$PWD/no-runtime timeout 20 target/release/luma-nearbyd status >status.log 2>&1 || rc=$?
[ "$rc" -ne 0 ] && [ "$rc" -ne 124 ] && [ "$rc" -lt 128 ] || { echo "luma-nearby status without a bus: exit $rc" >&2; cat status.log >&2; exit 1; }

%post
systemctl --no-reload --global preset luma-nearbyd.service >/dev/null 2>&1 || :

%files
%license LICENSE.md licenses
%doc README.md
%{_libexecdir}/luma-nearbyd
%{_bindir}/luma-nearby
%{_userunitdir}/luma-nearbyd.service
%{_userpresetdir}/85-luma-nearbyd.preset
%{_datadir}/dbus-1/services/org.projectluma.Nearby1.service
%{_datadir}/dbus-1/services/org.projectluma.Beam1.service
%{_datadir}/dbus-1/interfaces/org.projectluma.Nearby1.xml
%{_datadir}/dbus-1/interfaces/org.projectluma.Beam1.xml
%{_datadir}/dbus-1/interfaces/org.projectluma.Beam1.Route.xml
%{_datadir}/dbus-1/interfaces/org.projectluma.Beam1.Engine.xml
%dir %{_datadir}/luma-nearbyd
%dir %{_datadir}/luma-nearbyd/routes

%changelog
* Mon Nov 30 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- Device keys in the Secret Service (oo7), migrated from keys.json

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First release: the luma-nearbyd session service (ADR-059), org.projectluma.Nearby1
- Ed25519 transport key, trust store, reach setting with the ten-minute revert
- DNS-SD _luma-nearby._udp through Avahi with rotating keyed tokens and no names
- QUIC with TLS 1.3 raw public keys; six-digit SPAKE2 pairing bound to the connection
