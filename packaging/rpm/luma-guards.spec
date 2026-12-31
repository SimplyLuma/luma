# SPDX-License-Identifier: Apache-2.0
# Luma's small system guards as one native program (src/luma-guards). The units
# stay in luma-vitals; each runs the program under its guard's own name.
%global debug_package %{nil}

Name:           luma-guards
Version:        0.1.0
Release:        1.luma.1%{?dist}
Summary:        Luma's small system guards in one native program
# luma-guards: MPL-2.0. Crates linked into the binary (Cargo.lock): MIT OR
# Apache-2.0, MIT; memchr Unlicense OR MIT; unicode-ident with Unicode-3.0;
# rustix and linux-raw-sys Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT.
License:        MPL-2.0 AND (MIT OR Apache-2.0) AND MIT AND Unicode-3.0 AND (Unlicense OR MIT) AND (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT)
URL:            https://github.com/SimplyLuma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-guards-source.sh: the crate with every dependency
# vendored against Cargo.lock, so the build needs no network.
Source0:        luma-guards.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  systemd-rpm-macros
# The guards' tests run them on a private bus against a fake UPower, profiles service and logind.
BuildRequires:  dbus-daemon
BuildRequires:  python3
BuildRequires:  python3-gobject-base

%description
One native program for the guards that watch a computer from its start to its
end, started under each guard's own name by its own unit:
luma-vitals-power-guard steps the Performance power mode down to Balanced on
battery, puts the person's choice back when power returns, and powers off
cleanly when the battery runs flat on a charger too weak for the load.
luma-call-guard answers whether a call is up, for everything that would restart
the radio, the modem, its services or the phone by itself, and keeps logind from
restarting, turning off or sleeping while one runs. A person is asked by the
Shell, and may do it all the same (org.projectluma.CallGuard1).

%prep
%autosetup -n luma-guards

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked

%install
install -D -m 0755 target/release/luma-guards %{buildroot}%{_libexecdir}/luma-guards
ln -s luma-guards %{buildroot}%{_libexecdir}/luma-vitals-power-guard
ln -s luma-guards %{buildroot}%{_libexecdir}/luma-call-guard
install -D -m 0644 luma-call-guard.service %{buildroot}%{_unitdir}/luma-call-guard.service
install -D -m 0644 org.projectluma.CallGuard1.conf %{buildroot}%{_datadir}/dbus-1/system.d/org.projectluma.CallGuard1.conf
install -d %{buildroot}%{_unitdir}/multi-user.target.wants
ln -s ../luma-call-guard.service %{buildroot}%{_unitdir}/multi-user.target.wants/luma-call-guard.service
# Licence texts of every vendored crate, by crate.
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 50 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
cargo test --release --offline --locked 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
[ "$passed" -ge 6 ] && ! grep -q '^test result: FAILED' cargo-test.log || { echo "cargo test: $passed passed; expected at least 6" >&2; exit 1; }
# The tests written for the Python guard, against the installed program.
LUMA_POWER_GUARD=%{buildroot}%{_libexecdir}/luma-vitals-power-guard python3 tests/luma-vitals/test_power_guard.py -v 2>&1 | tee guard.log
[ "$(grep -c '(__main__\.PowerGuardTest\.test_[a-z_]*) \.\.\. ok$' guard.log)" -eq 13 ] || { echo "power guard: 13 tests must pass" >&2; exit 1; }
# A made-up modem on a private bus: an emergency call while every trigger fires.
LUMA_CALL_GUARD=%{buildroot}%{_libexecdir}/luma-call-guard python3 tests/luma-guards/test_call_guard.py -v
# It switches through the profiles API; it must never drive tuned or the platform itself.
if grep -aE 'tuned-adm|com\.redhat\.tuned|/sys/firmware/acpi/platform_profile|energy_performance_preference' %{buildroot}%{_libexecdir}/luma-guards; then exit 1; fi

%post
%systemd_post luma-call-guard.service

%preun
%systemd_preun luma-call-guard.service

%postun
%systemd_postun_with_restart luma-call-guard.service

%files
%license licenses/vendor
%{_libexecdir}/luma-guards
%{_libexecdir}/luma-vitals-power-guard
%{_libexecdir}/luma-call-guard
%{_unitdir}/luma-call-guard.service
%{_datadir}/dbus-1/system.d/org.projectluma.CallGuard1.conf
%{_unitdir}/multi-user.target.wants/luma-call-guard.service

%changelog
* Mon Dec 28 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- The power guard of luma-vitals, native: the same rules, files, bus calls and
  journal entries, without a Python interpreter in memory from start to end.
