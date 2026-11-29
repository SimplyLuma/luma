# SPDX-License-Identifier: Apache-2.0
# Hop remote connectivity: peer-to-peer QUIC between a person's own Luma devices across networks, and the
# minimal rendezvous (reflector, sealed-signal mailbox, relay) it uses.
%global debug_package %{nil}

Name:           luma-hop-net
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Peer-to-peer QUIC between a person's own Luma devices
# luma-hop-net: Apache-2.0. Crates linked into the binaries (Cargo.lock): mostly MIT OR Apache-2.0;
# ring Apache-2.0 AND ISC; rustls-webpki ISC; untrusted ISC; curve25519-dalek, subtle BSD-3-Clause;
# unicode-ident with Unicode-3.0; memchr Unlicense OR MIT; attohttpc (UPnP, via igd-next) MPL-2.0.
License:        Apache-2.0 AND (MIT OR Apache-2.0) AND MIT AND BSD-3-Clause AND ISC AND MPL-2.0 AND Unicode-3.0 AND (Unlicense OR MIT)
URL:            https://gitlab.com/simplyluma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-hop-net-source.sh: the crate with every dependency vendored against
# Cargo.lock, so the build needs no network.
Source0:        luma-hop-net.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc

%description
luma-hop-net connects a person's own Luma devices across networks: the same LAN first, then IPv6
direct, then hole-punched IPv4 (with PCP, NAT-PMP or UPnP-IGD port mappings where the router allows),
then an end-to-end encrypted relay. Every connection is QUIC with TLS 1.3 raw public keys (RFC 7250)
between ADR-054 device transport keys. Candidate offers are sealed to the peer's key and signed, so a
rendezvous reads none of them. The package carries the luma-hop-net tool (serve, dial, forward a local
port) and luma-hop-rendezvous (reflector, mailbox and relay).

%prep
%autosetup -n luma-hop-net

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked

%install
install -D -m 0755 target/release/luma-hop-net %{buildroot}%{_libexecdir}/luma-hop-net
install -D -m 0755 target/release/luma-hop-rendezvous %{buildroot}%{_libexecdir}/luma-hop-rendezvous
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 50 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
# Unit tests plus the in-process end-to-end tests (two nodes and a rendezvous on loopback: direct,
# punched and relayed routes). "0 passed" from a runner that reached nothing is a failure here.
cargo test --release --offline --locked 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
failed=$(grep -c '^test result: FAILED' cargo-test.log || true)
[ "$failed" -eq 0 ] && [ "$passed" -ge 12 ] || { echo "cargo test: $passed passed, $failed failed runs" >&2; exit 1; }

%files
%license LICENSE.md licenses
%doc README.md
%{_libexecdir}/luma-hop-net
%{_libexecdir}/luma-hop-rendezvous

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First release: candidate gathering (interfaces, reflector, PCP, NAT-PMP, UPnP-IGD), sealed and
  signed candidate exchange, UDP hole punching, QUIC over raw public keys, relay fallback, route
  switching under a stable peer address, route and RTT readout
