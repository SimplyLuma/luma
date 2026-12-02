# SPDX-License-Identifier: Apache-2.0
# Quick Share bridge for Luma Nearby: bridge/1 over the vendored rqs_lib
# (rquickshare core_lib, GPL-3.0; docs/nearby/provenance/quickshare.md). The
# Hand host starts it as a separate process, so only this binary is GPL.
%global debug_package %{nil}

Name:           luma-nearby-bridge-quickshare
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Quick Share bridge for Luma Nearby
# Bridge GPL-3.0-or-later, rqs_lib GPL-3.0-only, Google Nearby protos
# Apache-2.0, Chromium wire_format.proto BSD-3-Clause. Vendored crates
# (Cargo.lock): the rest below.
License:        GPL-3.0-or-later AND GPL-3.0-only AND Apache-2.0 AND BSD-3-Clause AND MIT AND MPL-2.0 AND (MIT OR Apache-2.0) AND (Unlicense OR MIT) AND (MIT OR BSD-3-Clause) AND (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT) AND Unicode-3.0 AND (BSD-2-Clause OR Apache-2.0 OR MIT)
URL:            https://projectluma.org
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-nearby-bridge-quickshare-source.sh: the bridge
# with every crate vendored against Cargo.lock, so the build needs no network.
Source0:        luma-nearby-bridge-quickshare.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  protobuf-compiler

%description
Lets Luma Nearby send files to and receive files from Android devices with
Quick Share on the same local network (mDNS discovery, UKEY2, Everyone
visibility). The Nearby host starts it as a sandboxed helper and talks to it
over bridge/1; received files are written only to the staging directory the
host gives it. No Bluetooth advertising: reach is the local network only.

%prep
%autosetup -n luma-nearby-bridge-quickshare

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked --bin luma-nearby-bridge-quickshare

%install
install -D -m 0755 target/release/luma-nearby-bridge-quickshare %{buildroot}%{_libexecdir}/luma-nearby-bridge-quickshare
install -D -m 0644 rqs_lib/LICENSE licenses/rqs_lib/LICENSE
# Licence texts of every vendored crate, by crate.
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 100 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
# Bridge 4 (peer events, name clamping, device kinds, one terminal event per
# send); rqs_lib 13 (mDNS endpoint info round trip, 12 ts-rs type exports). A
# runner that reached nothing ("0 passed") is a failure here.
cargo test --release --offline --locked -p luma-nearby-bridge-quickshare -p rqs_lib 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
failed=$(grep -c '^test result: FAILED' cargo-test.log || true)
[ "$failed" -eq 0 ] && [ "$passed" -ge 17 ] || { echo "cargo test: $passed passed, $failed failed runs; expected at least 17" >&2; exit 1; }

%files
%license licenses
%{_libexecdir}/luma-nearby-bridge-quickshare

%changelog
* Wed Dec 02 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-@RELEASE@
- Listen on 53533/tcp (the luma-nearby firewalld service); BLE fast-init advertisement while discovering

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- Quick Share bridge (bridge/1) over rqs_lib 378d8ae9: LAN mDNS discovery, files both ways, decline and refusal reporting.
