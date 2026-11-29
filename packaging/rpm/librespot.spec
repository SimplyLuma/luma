# SPDX-License-Identifier: MIT
# Packaging follows the Fedora Rust guidelines for a non-crates.io application
# with vendored dependencies: %%cargo_prep -v, %%cargo_license, and a
# cargo-vendor.txt manifest that generates bundled(crate(...)) Provides.
# Provenance review: docs/beam/provenance/spotify.md.

%global forgeurl https://github.com/librespot-org/librespot
%global commit   d36f9f1907e8cc9d68a93f8ebc6b627b1bf7267d
# PulseAudio output (PipeWire's pulse server), Avahi zeroconf over the system
# bus with the built-in mDNS responder as fallback, OpenSSL TLS.
%global features native-tls,pulseaudio-backend,with-avahi,with-libmdns

Name:           librespot
Version:        0.8.0
Release:        1.luma.1%{?dist}
Summary:        Open source Spotify Connect receiver

SourceLicense:  MIT
# librespot is MIT. Statically linked crates, from %%cargo_license_summary for
# the Linux targets with the features above.
License:        MIT AND Apache-2.0 AND BSD-3-Clause AND MPL-2.0 AND Unicode-3.0 AND Zlib AND (0BSD OR MIT OR Apache-2.0) AND (Apache-2.0 OR BSL-1.0) AND (Apache-2.0 OR MIT) AND (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT) AND (BSD-2-Clause OR Apache-2.0 OR MIT) AND (LGPL-3.0-or-later OR MPL-2.0) AND (MIT OR Apache-2.0 OR LGPL-2.1-or-later) AND (MIT OR BSD-3-Clause) AND (MIT OR Zlib OR Apache-2.0) AND (Unlicense OR MIT) AND (Zlib OR Apache-2.0 OR MIT)
URL:            %{forgeurl}
Source0:        %{forgeurl}/archive/v%{version}/librespot-%{version}.tar.gz
# cargo vendor-filterer --platform x86_64-unknown-linux-gnu
#   --platform aarch64-unknown-linux-gnu --no-default-features
#   --features %%{features} --versioned-dirs vendor
# (scripts/packages/build-librespot.sh)
Source1:        librespot-%{version}-vendor.tar.xz

ExclusiveArch:  %{rust_arches}

BuildRequires:  cargo-rpm-macros >= 26
BuildRequires:  gcc
BuildRequires:  pkgconfig(libpulse)
BuildRequires:  pkgconfig(libpulse-simple)
BuildRequires:  pkgconfig(openssl)

%description
librespot is an open source client library and receiver for Spotify Connect.
It shows up as a speaker in the Spotify apps, through zeroconf on the local
network or on the signed-in account, and plays to PulseAudio or PipeWire.
Playback needs a Spotify Premium account.

%prep
%autosetup -n librespot-%{version} -a1
%cargo_prep -v vendor

%build
# The release tarball has no git metadata for vergen.
export VERGEN_GIT_SHA=%{sub %{commit} 1 7}
export VERGEN_GIT_COMMIT_DATE=2025-11-10
%cargo_build -n -f %{features}
%{cargo_license_summary -n -f %{features}}
%{cargo_license -n -f %{features}} > LICENSE.dependencies
%{cargo_vendor_manifest}
# Keep only registry crates so the bundled(crate(...)) generator reads every line.
grep -v ' (/' cargo-vendor.txt > cargo-vendor.txt.registry
mv cargo-vendor.txt.registry cargo-vendor.txt

%install
install -Dpm0755 target/rpm/librespot %{buildroot}%{_bindir}/librespot

%check
export VERGEN_GIT_SHA=%{sub %{commit} 1 7}
export VERGEN_GIT_COMMIT_DATE=2025-11-10
%cargo_test -n -f %{features} -- --workspace
%{buildroot}%{_bindir}/librespot --version
# Both zeroconf backends and the PulseAudio sink are built in.
zeroconf=$(%{buildroot}%{_bindir}/librespot --zeroconf-backend none 2>&1 || :)
printf '%s\n' "$zeroconf" | grep -q 'values: avahi, libmdns$'
%{buildroot}%{_bindir}/librespot --backend '?' | grep -q '^- pulseaudio'

%files
%license LICENSE LICENSE.dependencies cargo-vendor.txt
%doc README.md CHANGELOG.md
%{_bindir}/librespot

%changelog
* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.8.0-1.luma.1
- Package librespot 0.8.0 for the Beam Spotify Connect bridge
