# SPDX-License-Identifier: Apache-2.0
# Glide (ADR-063): keyboard and mouse across a person's own Luma devices. The
# session service the Shell's edge picker (gnome-shell 0413) talks to.
%global debug_package %{nil}

Name:           luma-glide
Version:        0.1.0
Release:        1.luma.6%{?dist}
Summary:        Keyboard and mouse across a person's own Luma devices
# luma-glide: Apache-2.0. Crates linked into the binary (Cargo.lock): mostly
# MIT OR Apache-2.0; curve25519-dalek and subtle BSD-3-Clause; memchr
# Unlicense OR MIT; unicode-ident with Unicode-3.0; rustix and linux-raw-sys
# Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT.
License:        Apache-2.0 AND (MIT OR Apache-2.0) AND MIT AND BSD-3-Clause AND Unicode-3.0 AND (Unlicense OR MIT) AND (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT)
URL:            https://gitlab.com/simplyluma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-glide-source.sh: the crate with every dependency
# vendored against Cargo.lock, so the build needs no network.
Source0:        luma-glide.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  systemd-rpm-macros
# The sign-in tests (check) run the daemon beside stand-ins on their own session bus.
BuildRequires:  dbus-daemon
# Mutter's InputCapture and RemoteDesktop (ConnectToEIS).
Requires:       mutter
# Peers come from offers in Connect Sync's glide zone.
Recommends:     luma-connect-sync

%description
The luma-glide session service (ADR-063). Pushing the pointer through a screen
edge moves the keyboard and mouse to another of the account's devices: Mutter's
InputCapture on the controlling device, RemoteDesktop over EIS on the
controlled one, one UDP socket with Noise IK between them. Only devices with a
current offer in Luma Connect Sync's glide zone are accepted. It serves
org.projectluma.Glide1 on the session bus.

%prep
%autosetup -n luma-glide

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked

%install
install -D -m 0755 target/release/luma-glide %{buildroot}%{_libexecdir}/luma-glide
install -D -m 0644 data/luma-glide.service %{buildroot}%{_userunitdir}/luma-glide.service
install -D -m 0644 data/85-luma-glide.preset %{buildroot}%{_userpresetdir}/85-luma-glide.preset
install -D -m 0644 data/org.projectluma.Glide1.service %{buildroot}%{_datadir}/dbus-1/services/org.projectluma.Glide1.service
install -D -m 0644 data/org.projectluma.Glide1.xml %{buildroot}%{_datadir}/dbus-1/interfaces/org.projectluma.Glide1.xml
# Licence texts of every vendored crate, by crate.
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 50 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
# Every test binary must run tests; "0 passed" from a runner that reached
# nothing is a failure here. 19 in the binary, 11 in tests/sign_in.rs.
cargo test --release --offline --locked 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
failed=$(grep -c '^test result: FAILED' cargo-test.log || true)
[ "$failed" -eq 0 ] && [ "$passed" -ge 30 ] || { echo "cargo test: $passed passed, $failed failed runs; expected at least 30" >&2; exit 1; }
# Without a session bus the client fails with an error, not a panic or a hang.
rc=0
env -u DBUS_SESSION_BUS_ADDRESS XDG_RUNTIME_DIR=$PWD/no-runtime timeout 20 target/release/luma-glide status >status.log 2>&1 || rc=$?
[ "$rc" -ne 0 ] && [ "$rc" -ne 124 ] && [ "$rc" -lt 128 ] || { echo "luma-glide status without a bus: exit $rc" >&2; cat status.log >&2; exit 1; }

%post
# Every install and upgrade: a person's own disable (in their home) still wins.
systemctl --no-reload --global preset luma-glide.service >/dev/null 2>&1 || :

%files
%license LICENSE.md licenses
%doc README.md
%{_libexecdir}/luma-glide
%{_userunitdir}/luma-glide.service
%{_userpresetdir}/85-luma-glide.preset
%{_datadir}/dbus-1/services/org.projectluma.Glide1.service
%{_datadir}/dbus-1/interfaces/org.projectluma.Glide1.xml

%changelog
* Sat Nov 28 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First release: the luma-glide session service (ADR-063), org.projectluma.Glide1
  on the session bus, enabled for every user by a systemd user preset
- Controlling device: Mutter InputCapture with one barrier on the picked edge;
  controlled device: Mutter RemoteDesktop over EIS
- One UDP socket with Noise IK (25519, ChaChaPoly, BLAKE2s); peers only from
  current offers in Luma Connect Sync's glide zone
