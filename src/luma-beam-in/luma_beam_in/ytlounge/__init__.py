# SPDX-License-Identifier: MPL-2.0
"""YouTube lounge receiver for the Beam youtube bridge.

A "lounge screen" is what YouTube's own TV apps register as: phones and
browsers running YouTube pair with it through a "Link with TV code" pairing
code, or through DIAL on the LAN, and then send playback commands over the
lounge channel. This is not Google Cast and uses no device keys or device
authentication; see docs/beam/provenance/youtube.md.

    lounge   pairing (screen id, lounge token, pairing code) and the bind channel
    player   mpv over its JSON IPC socket (yt-dlp resolves the streams)
    dial     DIAL server and SSDP responder exposing only the YouTube app
"""
