# Vendored GNOME Network Displays sources

This directory holds the Wi-Fi Display (Miracast) and MS-MICE stack of
**GNOME Network Displays** (GND), used by `luma-cast-miracast`.

| | |
| --- | --- |
| Upstream | <https://gitlab.gnome.org/GNOME/gnome-network-displays> |
| Revision | `8c6a4de2e0944db414bc7a54a35785773622f36d` (`0.98.0-4-g8c6a4de`, 2026-01-23, "Fix multiple memory leaks causing heap corruption") |
| Upstream paths | `src/nd-*.{c,h}` (sinks, providers, firewalld helper, URI helpers), `src/wfd/*.{c,h}` (RTSP server, WFD client, media factory, codecs), `data/P2P-WiFi-Display.xml` |
| License | GPL-3.0-or-later (`COPYING`, unchanged) |
| Copyright | The GNOME Network Displays authors, including Benjamin Berg and Pedro Sader Azevedo; see the per-file headers and upstream `AUTHORS` |

Only the files listed above were taken. The GTK application, the D-Bus
daemon, the portal and the Chromecast sinks were not vendored.

## Why a separate process

GND is GPL-3.0-or-later. The Luma Cast core (`luma-cast`, MPL-2.0) never
links it. `luma-cast-miracast` is its own executable and its own RPM
(GPL-3.0-or-later), and it talks to the core only over the
`org.projectluma.Cast1.Backend` D-Bus interface and the LCF1 frame socket
documented in `docs/architecture/luma-cast-backends.md`. The interface XML is
MPL-2.0 and is only read at build time by `gdbus-codegen`.

## Changes

Every change to an upstream file is marked with a `Luma:` comment and listed
in [MODIFICATIONS.md](MODIFICATIONS.md). The full diff against the pristine
revision can be regenerated with:

```sh
git -C gnome-network-displays checkout 8c6a4de2e0944db414bc7a54a35785773622f36d
diff -ruN -x meson.build -x data gnome-network-displays/src src/luma-cast/backends/miracast/gnd
```

Improvements that are not Luma-specific (the memory-safety and state-machine
fixes) should be offered upstream.
