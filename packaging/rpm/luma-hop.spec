# SPDX-License-Identifier: Apache-2.0
# Hop: remote access to a person's own Luma devices (docs/hop). The session
# service and the viewer command.
%global debug_package %{nil}

Name:           luma-hop
Version:        0.1.0
Release:        1.luma.11%{?dist}
Summary:        Remote access to a person's own Luma devices
# luma-hop and luma-hop-net: Apache-2.0. Crates linked into the binary
# (Cargo.lock): mostly MIT OR Apache-2.0; ring Apache-2.0 AND ISC; rustls-webpki
# ISC; untrusted ISC; unicode-ident with Unicode-3.0; memchr Unlicense OR MIT;
# zerocopy BSD-2-Clause OR Apache-2.0 OR MIT; ed25519-dalek, x25519-dalek,
# curve25519-dalek and subtle BSD-3-Clause; attohttpc (UPnP, via igd-next)
# MPL-2.0 (as in luma-hop-net.spec).
License:        Apache-2.0 AND (MIT OR Apache-2.0) AND MIT AND BSD-3-Clause AND ISC AND MPL-2.0 AND Unicode-3.0 AND (Unlicense OR MIT) AND (BSD-2-Clause OR Apache-2.0 OR MIT)
URL:            https://gitlab.com/simplyluma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-hop-source.sh: the crate with every dependency
# vendored against Cargo.lock, so the build needs no network.
Source0:        luma-hop.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
# Linker, and ring's C and assembly.
BuildRequires:  gcc
BuildRequires:  systemd-rpm-macros
# The sign-in tests (check) run the daemon beside stand-ins on their own session bus.
BuildRequires:  dbus-daemon
# The RDP host, patched to listen on a unix socket (patches/gnome-remote-desktop 0001).
Requires:       gnome-remote-desktop >= 50.2-2.luma.1
# The Hop window and its RDP client (libfreerdp3); `luma-hop view` and Hop1.Connect run it.
Requires:       luma-hop-viewer
Requires:       openssl
Requires:       libsecret
# Password checks, lockout, unlock and the admin-gated switch (docs/hop/security.md P-3).
# From luma.3 on it opens nothing once luma-hop withdraws a check.
Requires:       luma-hop-auth >= 0.1.0-1.luma.3
# Peers come from offers in Connect Sync's hop zone.
Recommends:     luma-connect-sync

%description
The luma-hop session service. Another of the account's devices connects over
TLS 1.3 with raw Ed25519 public keys (RFC 7250), proves the person with this
account's password through luma-hop-auth on every connection (and approval
here as well when someone is at this device), and is then carried to gnome-remote-desktop, which serves RDP on a
unix socket only. It serves org.projectluma.Hop1 on the session bus. Nothing is
served until "Allow my devices to Hop in" is on.

%prep
# luma-hop-net sits beside luma-hop in the archive (Cargo.toml: path = "../luma-hop-net").
%autosetup -n luma-hop

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked

%install
install -D -m 0755 target/release/luma-hop %{buildroot}%{_libexecdir}/luma-hop
install -d %{buildroot}%{_bindir}
ln -s ../libexec/luma-hop %{buildroot}%{_bindir}/luma-hop
install -D -m 0644 data/luma-hop.service %{buildroot}%{_userunitdir}/luma-hop.service
install -D -m 0644 data/85-luma-hop.preset %{buildroot}%{_userpresetdir}/85-luma-hop.preset
install -D -m 0644 data/org.projectluma.Hop1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Hop1.service
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 50 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
# 47 in the binary, 23 in tests/sign_in.rs (one Desk at a time: Hop's port is fixed).
cargo test --release --offline --locked 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
failed=$(grep -c '^test result: FAILED' cargo-test.log || true)
[ "$failed" -eq 0 ] && [ "$passed" -ge 70 ] || { echo "cargo test: $passed passed, $failed failed runs; expected at least 70" >&2; exit 1; }
# Without a session bus the daemon fails with an error, not a panic or a hang.
rc=0
env -u DBUS_SESSION_BUS_ADDRESS XDG_RUNTIME_DIR=$PWD/no-runtime timeout 20 target/release/luma-hop daemon >daemon.log 2>&1 || rc=$?
[ "$rc" -eq 1 ] || { echo "luma-hop daemon without a bus: exit $rc" >&2; cat daemon.log >&2; exit 1; }

%post
systemctl --no-reload --global preset luma-hop.service >/dev/null 2>&1 || :

%files
%license LICENSE.md licenses
%doc README.md
%{_bindir}/luma-hop
%{_libexecdir}/luma-hop
%{_userunitdir}/luma-hop.service
%{_userpresetdir}/85-luma-hop.preset
%{_datadir}/dbus-1/services/org.projectluma.Hop1.service
