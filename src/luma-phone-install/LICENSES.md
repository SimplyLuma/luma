# Crates that get built in

From `cargo tree -e normal --format "{p}|{l}"` for Linux, Windows, macOS and WebAssembly; `Cargo.lock` pins them. Nothing here is GPL, LGPL or MPL.

| Crate | Version | Licence | In |
|---|---|---|---|
| base64 | 0.23.1 | MIT OR Apache-2.0 | native |
| bitflags | 2.13.2 | MIT OR Apache-2.0 | native |
| block-buffer | 0.10.4 | MIT OR Apache-2.0 | native, pretend, publish |
| bumpalo | 3.20.4 | MIT OR Apache-2.0 | web |
| bytes | 1.12.2 | MIT | native |
| cfg-if | 1.0.5 | MIT OR Apache-2.0 | native, pretend, publish, web |
| cipher | 0.4.4 | MIT OR Apache-2.0 | publish |
| core-foundation | 0.10.1 | MIT OR Apache-2.0 | native |
| core-foundation-sys | 0.8.7 | MIT OR Apache-2.0 | native |
| cpufeatures | 0.2.17 | MIT OR Apache-2.0 | native, pretend, publish |
| crypto-common | 0.1.7 | MIT OR Apache-2.0 | native, pretend, publish |
| ct-codecs | 1.1.8 | MIT | publish |
| digest | 0.10.7 | MIT OR Apache-2.0 | native, pretend, publish |
| futures-core | 0.3.34 | MIT OR Apache-2.0 | native, web |
| futures-task | 0.3.34 | MIT OR Apache-2.0 | web |
| futures-util | 0.3.34 | MIT OR Apache-2.0 | web |
| generic-array | 0.14.7 | MIT | native, pretend, publish |
| getrandom | 0.2.17 | MIT OR Apache-2.0 | native, publish |
| hmac | 0.12.1 | MIT OR Apache-2.0 | publish |
| http | 1.6.0 | MIT OR Apache-2.0 | native |
| httparse | 1.10.1 | MIT OR Apache-2.0 | native |
| inout | 0.1.4 | MIT OR Apache-2.0 | publish |
| io-kit-sys | 0.5.0 | MIT OR Apache-2.0 | native |
| itoa | 1.0.19 | MIT OR Apache-2.0 | native, publish, web |
| js-sys | 0.3.108 | MIT OR Apache-2.0 | web |
| libc | 0.2.192 | MIT OR Apache-2.0 | native, publish |
| linux-raw-sys | 0.12.1 | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | native |
| log | 0.4.35 | MIT OR Apache-2.0 | native |
| mach2 | 0.5.0 | BSD-2-Clause OR MIT OR Apache-2.0 | native |
| memchr | 2.8.4 | Unlicense OR MIT | native, publish, web |
| minisign | 0.7.9 | MIT | publish |
| minisign-verify | 0.2.5 | MIT | native, publish, web |
| nusb | 0.2.10 | Apache-2.0 OR MIT | native |
| once_cell | 1.21.4 | MIT OR Apache-2.0 | native |
| pbkdf2 | 0.12.2 | MIT OR Apache-2.0 | publish |
| percent-encoding | 2.3.2 | MIT OR Apache-2.0 | native |
| pin-project-lite | 0.2.19 | Apache-2.0 OR MIT | web |
| pollster | 0.4.0 | Apache-2.0 OR MIT | native |
| proc-macro2 | 1.0.112 | MIT OR Apache-2.0 | native, publish, web |
| quote | 1.0.47 | MIT OR Apache-2.0 | native, publish, web |
| ring | 0.17.14 | Apache-2.0 AND ISC | native |
| rpassword | 7.5.5 | Apache-2.0 | publish |
| rtoolbox | 0.0.8 | Apache-2.0 | publish |
| rustix | 1.1.7 | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | native |
| rustls | 0.23.49 | Apache-2.0 OR ISC OR MIT | native |
| rustls-pki-types | 1.16.0 | MIT OR Apache-2.0 | native |
| rustls-webpki | 0.103.17 | ISC | native |
| ruzstd | 0.8.3 | MIT | pretend |
| salsa20 | 0.10.2 | MIT OR Apache-2.0 | publish |
| scrypt | 0.11.0 | MIT OR Apache-2.0 | publish |
| serde | 1.0.230 | MIT OR Apache-2.0 | native, publish, web |
| serde_core | 1.0.230 | MIT OR Apache-2.0 | native, publish, web |
| serde_derive | 1.0.230 | MIT OR Apache-2.0 | native, publish, web |
| serde_json | 1.0.157 | MIT OR Apache-2.0 | native, publish, web |
| serde_spanned | 1.1.3 | MIT OR Apache-2.0 | publish |
| sha2 | 0.10.9 | MIT OR Apache-2.0 | native, pretend, publish |
| slab | 0.4.12 | MIT | native, web |
| subtle | 2.6.1 | BSD-3-Clause | native, publish |
| syn | 3.0.10 | MIT OR Apache-2.0 | native, publish, web |
| toml | 0.9.12+spec-1.1.0 | MIT OR Apache-2.0 | publish |
| toml_datetime | 0.7.5+spec-1.1.0 | MIT OR Apache-2.0 | publish |
| toml_parser | 1.1.7+spec-1.1.0 | MIT OR Apache-2.0 | publish |
| toml_writer | 1.2.0+spec-1.1.0 | MIT OR Apache-2.0 | publish |
| typenum | 1.20.1 | MIT OR Apache-2.0 | native, pretend, publish |
| unicode-ident | 1.0.27 | (MIT OR Apache-2.0) AND Unicode-3.0 | native, publish, web |
| untrusted | 0.9.0 | ISC | native |
| ureq | 3.6.1 | MIT OR Apache-2.0 | native |
| ureq-proto | 0.7.3 | MIT OR Apache-2.0 | native |
| utf8-zero | 0.8.1 | MIT OR Apache-2.0 | native |
| wasm-bindgen | 0.2.131 | MIT OR Apache-2.0 | web |
| wasm-bindgen-futures | 0.4.81 | MIT OR Apache-2.0 | web |
| wasm-bindgen-macro | 0.2.131 | MIT OR Apache-2.0 | web |
| wasm-bindgen-macro-support | 0.2.131 | MIT OR Apache-2.0 | web |
| wasm-bindgen-shared | 0.2.131 | MIT OR Apache-2.0 | web |
| webpki-roots | 1.0.12 | CDLA-Permissive-2.0 (list of root certificates) | native |
| windows-link | 0.101.0 | MIT OR Apache-2.0 | native |
| windows-sys | 0.101.0 | MIT OR Apache-2.0 | native |
| winnow | 0.7.15 | MIT | publish |
| winnow | 1.0.5 | MIT | publish |
| zeroize | 1.9.2 | Apache-2.0 OR MIT | native |
| zmij | 1.0.23 | MIT | native, publish, web |
| zstd | 0.13.6 | BSD-3-Clause | publish |
| zstd-safe | 7.4.2 | BSD-3-Clause | publish |
| zstd-sys | 2.2.1+zstd.1.6.0 | BSD-3-Clause AND BSD-2-Clause | publish |
