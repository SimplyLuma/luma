# SPDX-License-Identifier: Apache-2.0
# Beam (ADR-060): the Beam protocol and media pipeline. luma-beam sends and
# receives Beam sessions (docs/beam/protocol.md) and measures them.
%global debug_package %{nil}

Name:           luma-beam
Version:        0.1.0
Release:        1.luma.2%{?dist}
Summary:        Beam screen casting protocol and media pipeline
# luma-beam: Apache-2.0. Crates linked into the binary (Cargo.lock): mostly
# MIT OR Apache-2.0; MIT; Unicode-3.0 (ICU); ring Apache-2.0 AND ISC; rustls
# webpki ISC; BSD-3-Clause; memchr Unlicense OR MIT; rustix and linux-raw-sys
# Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT.
License:        Apache-2.0 AND (MIT OR Apache-2.0) AND MIT AND Unicode-3.0 AND ISC AND BSD-3-Clause AND (Unlicense OR MIT) AND (Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT)
URL:            https://gitlab.com/simplyluma/luma
ExclusiveArch:  x86_64 aarch64
# scripts/packages/build-luma-beam-source.sh: the workspace with every
# dependency vendored against Cargo.lock, so the build needs no network.
Source0:        luma-beam.tar.gz

BuildRequires:  cargo >= 1.85
BuildRequires:  rust >= 1.85
BuildRequires:  gcc
BuildRequires:  pkgconfig(gstreamer-1.0)
BuildRequires:  pkgconfig(gstreamer-app-1.0)
BuildRequires:  pkgconfig(gstreamer-video-1.0)
# %%check: videotestsrc, appsrc/appsink, parsers, fakevideosink, openh264; wavparse for media mode.
BuildRequires:  gstreamer1-plugins-base
BuildRequires:  gstreamer1-plugins-bad-free
BuildRequires:  gstreamer1-plugin-openh264
BuildRequires:  gstreamer1-plugins-good
# %%check: window mode composes on GL (headless: Mesa llvmpipe, surfaceless EGL).
BuildRequires:  mesa-dri-drivers
BuildRequires:  mesa-libEGL
# opengl (glshader, glvideomixer) for window mode.
Requires:       gstreamer1-plugins-base
# h264parse/h265parse, va (VA-API), v4l2codecs (stateless V4L2), fakevideosink.
Requires:       gstreamer1-plugins-bad-free
# pipewiresrc for portal screen casts; pulsesrc for system audio, v4l2 encoders.
Requires:       pipewire-gstreamer
Requires:       gstreamer1-plugins-good
Requires:       xdg-desktop-portal
Recommends:     gstreamer1-plugin-openh264
Recommends:     gstreamer1-plugin-libav

%description
Beam (ADR-060) sends a screen, a virtual monitor or a window to another Luma
device and receives one: the W3C Open Screen Network Protocol with the Luma
mirroring extension over QUIC (docs/beam/protocol.md). Capture goes through
mutter's ScreenCast for the screen the Shell chose, or the xdg-desktop-portal
ScreenCast, so windows hidden from capture stay hidden;
H.264 and HEVC are encoded and decoded in hardware where the device has it
(VA-API, V4L2 stateful and stateless), with software fallback, and audio is
Opus. luma-beam probe, send, receive and bench run and measure sessions;
luma-nearbyd runs each cast in luma-beam-engine.

%prep
%autosetup -n luma-beam

%build
export CARGO_HOME=$PWD/.cargo-home
cargo build --release --offline --locked

%install
install -D -m 0755 target/release/luma-beam %{buildroot}%{_bindir}/luma-beam
install -D -m 0755 target/release/luma-beam-engine %{buildroot}%{_libexecdir}/luma-beam-engine
# Licence texts of every vendored crate, by crate.
(cd vendor && find . -mindepth 2 -maxdepth 2 -type f \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' -o -iname 'UNLICENSE*' \) -print0 |
  while IFS= read -r -d '' file; do install -D -m 0644 "$file" "../licenses/vendor/$file"; done)
found=$(find licenses/vendor -type f | wc -l)
[ "$found" -gt 100 ] || { echo "only $found vendored licence files were found" >&2; exit 1; }

%check
export CARGO_HOME=$PWD/.cargo-home
# Window-mode composition tests fail instead of skipping when GL is missing;
# the build root has no display, so GL runs on surfaceless EGL.
export LUMA_BEAM_REQUIRE_GL=1
export GST_GL_WINDOW=surfaceless GST_GL_PLATFORM=egl
# Every test binary must run tests; "0 passed" from a runner that reached
# nothing is a failure. proto 10, transport 3, media 3, luma-beam 6, loopback 3.
cargo test --release --offline --locked --workspace 2>&1 | tee cargo-test.log
passed=$(sed -n 's/^test result: ok\. \([0-9]*\) passed.*/\1/p' cargo-test.log | awk '{s+=$1} END {print s+0}')
failed=$(grep -c '^test result: FAILED' cargo-test.log || true)
[ "$failed" -eq 0 ] && [ "$passed" -ge 40 ] || { echo "cargo test: $passed passed, $failed failed runs; expected at least 40" >&2; exit 1; }
# A real session over loopback QUIC when the build root can encode and decode.
if target/release/luma-beam probe | grep -q openh264dec; then
  timeout 60 target/release/luma-beam bench --codecs h264 --sw-only --sink fake --size 1280x720 --fps 30 --duration 3 -q >bench.log 2>&1
  grep -E 'RESULT .* lost=0 .*marks_bad=0' bench.log || { cat bench.log >&2; exit 1; }
fi

%files
%license LICENSE.md licenses
%doc README.md
%{_bindir}/luma-beam
%{_libexecdir}/luma-beam-engine

%changelog
* Mon Nov 30 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.2
- luma-beam-engine: casts for luma-nearbyd over the engine socket; media
  mode and the input back-channel; capture of a monitor or window the Shell
  chose through mutter's ScreenCast without a second dialog

* Sun Nov 29 2026 Project Luma <maintainers@projectluma.org> - 0.1.0-1.luma.1
- First release: Beam protocol (OSP messages and the Luma mirroring extension),
  QUIC transport, portal capture, VA-API/V4L2/software H.264 and HEVC, Opus,
  and the probe/send/receive/bench CLI
