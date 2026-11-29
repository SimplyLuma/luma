# SPDX-License-Identifier: Apache-2.0
# Hop: remote access to a person's own Luma devices (docs/hop). The session
# service, the viewer command and the PAM helper.
%global debug_package %{nil}

Name:           luma-hop
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Remote access to a person's own Luma devices
# luma-hop: Apache-2.0. Crates linked into the binary (Cargo.lock): mostly
# MIT OR Apache-2.0; ring Apache-2.0 AND ISC; rustls-webpki ISC; untrusted ISC;
# unicode-ident with Unicode-3.0; memchr Unlicense OR MIT; zerocopy
# BSD-2-Clause OR Apache-2.0 OR MIT.
License:        Apache-2.0 AND (MIT OR Apache-2.0) AND MIT AND ISC AND Unicode-3.0 AND (Unlicense OR MIT) AND (BSD-2-Clause OR Apache-2.0 OR MIT)
URL:            https://gitlab.com/simplyluma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-hop-source.sh: the crate with every dependency
# vendored against Cargo.lock, so the build needs no network.
Source0:        luma-hop.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  pam-devel
BuildRequires:  systemd-rpm-macros
BuildRequires:  glib2
# The RDP host, patched to listen on a unix socket (patches/gnome-remote-desktop 0001).
Requires:       gnome-remote-desktop >= 50.2-2.luma.1
# The viewer's RDP client (sdl-freerdp, Wayland native).
Requires:       freerdp
Requires:       openssl
Requires:       libsecret
Requires:       pam
# Peers come from offers in Connect Sync's hop zone.
Recommends:     luma-connect-sync

%description
The luma-hop session service. Another of the account's devices connects over
TLS 1.3 with raw Ed25519 public keys (RFC 7250), proves the person with this
account's password through PAM (or approval here when someone is at this
device), and is then carried to gnome-remote-desktop, which serves RDP on a
unix socket only. It serves org.projectluma.Hop1 on the session bus. Nothing is
served until "Allow my devices to Hop in" is on.

%prep
%autosetup -n luma-hop

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked
gcc %{optflags} -o luma-hop-auth auth/luma-hop-auth.c -lpam %{build_ldflags}

%install
install -D -m 0755 target/release/luma-hop %{buildroot}%{_libexecdir}/luma-hop
install -D -m 0755 luma-hop-auth %{buildroot}%{_libexecdir}/luma-hop-auth
install -d %{buildroot}%{_bindir}
ln -s ../libexec/luma-hop %{buildroot}%{_bindir}/luma-hop
install -D -m 0644 data/luma-hop.pam %{buildroot}%{_sysconfdir}/pam.d/luma-hop
install -D -m 0644 data/luma-hop.service %{buildroot}%{_userunitdir}/luma-hop.service
install -D -m 0644 data/85-luma-hop.preset %{buildroot}%{_userpresetdir}/85-luma-hop.preset
install -D -m 0644 data/org.projectluma.Hop1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Hop1.service
install -D -m 0644 data/org.projectluma.hop.gschema.xml %{buildroot}%{_datadir}/glib-2.0/schemas/org.projectluma.hop.gschema.xml
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 50 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
glib-compile-schemas --strict --dry-run data
# keys 1, tls 1, peers 1, proto 1.
cargo test --release --offline --locked 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
failed=$(grep -c '^test result: FAILED' cargo-test.log || true)
[ "$failed" -eq 0 ] && [ "$passed" -ge 4 ] || { echo "cargo test: $passed passed, $failed failed runs; expected at least 4" >&2; exit 1; }
# The helper refuses another account and bad usage without reading a password.
echo x | ./luma-hop-auth --user not-$(id -un) && exit 1 || [ $? -eq 3 ]
./luma-hop-auth </dev/null && exit 1 || [ $? -eq 3 ]
# Without a session bus the daemon fails with an error, not a panic or a hang.
rc=0
env -u DBUS_SESSION_BUS_ADDRESS XDG_RUNTIME_DIR=$PWD/no-runtime timeout 20 target/release/luma-hop daemon >daemon.log 2>&1 || rc=$?
[ "$rc" -eq 1 ] || { echo "luma-hop daemon without a bus: exit $rc" >&2; cat daemon.log >&2; exit 1; }

%files
%license LICENSE.md licenses
%doc README.md
%{_bindir}/luma-hop
%{_libexecdir}/luma-hop
%{_libexecdir}/luma-hop-auth
%config(noreplace) %{_sysconfdir}/pam.d/luma-hop
%{_userunitdir}/luma-hop.service
%{_userpresetdir}/85-luma-hop.preset
%{_datadir}/dbus-1/services/org.projectluma.Hop1.service
%{_datadir}/glib-2.0/schemas/org.projectluma.hop.gschema.xml
