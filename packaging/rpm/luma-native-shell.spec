# SPDX-License-Identifier: GPL-2.0-or-later
# Small programs that take over parts of the shell. The Dock is the first; gnome-shell starts it
# when org.project_luma.shell-state native-dock is on.
%global debug_package %{nil}

Name:           luma-native-shell
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Parts of the Luma shell as small programs
# The pieces: GPL-2.0-or-later. Crates linked into them (Cargo.lock): mostly MIT OR Apache-2.0. One is
# Apache-2.0 only, so the programs as a whole are used under version 3 of the GPL.
License:        GPL-2.0-or-later AND (MIT OR Apache-2.0) AND MIT AND Apache-2.0 AND BSD-3-Clause AND BSD-2-Clause AND Zlib AND Unicode-3.0 AND (Unlicense OR MIT) AND (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT)
URL:            https://github.com/SimplyLuma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-native-shell-source.sh: every dependency vendored against Cargo.lock.
Source0:        luma-native-shell.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
# The look, and the words the shell and the Dock share.
Requires:       gnome-shell

%description
Parts of the Luma shell as programs of their own. luma-dock draws the Dock on a layer surface and
says what the person does on it; gnome-shell starts it, places it and does what it asks.

%prep
%autosetup -n luma-native-shell

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked

%install
install -D -m 0755 target/release/luma-dock %{buildroot}%{_libexecdir}/luma-dock
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 50 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
cargo test --release --offline --locked 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
failed=$(grep -c '^test result: FAILED' cargo-test.log || true)
[ "$failed" -eq 0 ] && [ "$passed" -ge 15 ] || { echo "cargo test: $passed passed, $failed failed runs" >&2; exit 1; }

%files
%license licenses
%doc README.md
%{_libexecdir}/luma-dock

%changelog
* Tue Dec 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First release: the Dock
