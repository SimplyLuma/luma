# ADR-062: Universal Clipboard

- **Status:** Accepted
- **Date:** 2026-11-27
- **Owner:** Project Luma
- **Review basis:** ADR-054 §3 ("Clipboard and Handoff": Computer and Handheld, never TV; live, never stored) and §6a (peer lane); ADR-055 §5 (per-device records HPKE-wrapped to member keys); `luma-connect-sync` and GNOME Shell 50 with Luma's patches on main (3afda539); Mutter 50 `MetaSelection`; Apple Universal Clipboard (Handoff), as of November 2026
- **Revisit trigger:** the peer lane (`luma-sync-net`) ships; Mutter gains a multi-format memory selection source or GJS supports callback vfuncs; a request for clipboard history across devices
- **Extends:** ADR-054, ADR-055

## User problem

Someone copies a paragraph, a photo or a file on the Dell and pastes it on the Surface a few seconds later. They expect it to just be there, as on Apple devices, without a share sheet or a cloud folder, and without their passwords travelling anywhere.

## Decision

1. **Scope.** Only devices of the person's own account, members of the signed member list (ADR-054 §1), Computers and Handhelds. A TV never receives a copy and never shares one.
2. **One copy, two minutes.** Each device keeps at most one record, named by its device ID, in a `clipboard` zone. A copy expires 120 s after it was made: readers ignore it after `expires`, and its writer deletes the record and its pieces then (a timer, and every full cycle as a fallback). Copying something that isn't shared (a secret, a format that isn't carried, a copy over the size cap) withdraws the device's previous copy too.
3. **End-to-end encrypted twice.** The record is sealed under the zone key like every record; the copy inside is sealed again under a fresh content key that is HPKE-wrapped to each eligible member's X25519 key, as Continue does (ADR-055 §5). The Hub sees an opaque zone, a size and a time. Above 128 KB the sealed copy is stored as Hub pieces of under 4 MB.
4. **What travels.** Plain and rich text, images (PNG, JPEG, WebP, GIF, SVG) and files, up to 16 MB in all and 64 files; folders stay. Files are read by Connect Sync from the paths the copy names and written on the receiving device under `~/.cache/luma/clipboard/` (0700, kept an hour), named there by `text/uri-list`.
5. **Never secrets.** A copy whose formats carry a password-manager or sensitive hint (`x-kde-passwordManagerHint`, any `*sensitive*` or `*concealed*` format, the nspasteboard concealed and transient types, Windows' cloud-clipboard opt-outs, CopyQ's hidden format), and any copy made while a password manager or one-time-code app has focus, is never read past its format list and never leaves the device. The shell decides first; Connect Sync checks the same rules again. Such a copy still counts as the device's newest copy.
6. **Who wins.** A copy from another device is put on the clipboard only if it was made after the last copy made here (wall clocks, NTP), and never shared back. While the screen is locked it waits for unlock.
7. **No polling.** The writer posts one record; the Hub's change feed wakes the other devices' long-poll at once, and Connect Sync reads the clipboard zone on its own thread, apart from the full sync cycle, then signals the shell (`ClipboardChanged`). When the peer lane exists, copies between devices on the same network move over it; the record format stays.
8. **The shell owns the clipboard.** On Wayland only the compositor reads the clipboard in the background. `js/ui/lumaClipboard.js` (gnome-shell patch 0409) watches `MetaSelection::owner-changed`, reads the formats it carries with `meta_selection_transfer_async` and hands them to `org.projectluma.ConnectSync1.PublishClipboard`; it applies a remote copy with a `MetaSelectionSourceMemory`. Only the Shell (and Settings) may call the clipboard methods.
9. **On by default.** A Clipboard switch sits with the other Sync categories in Settings › Luma account › Sync (gnome-control-center 0117), on by default. Off on a device means its copies stay there and others' copies don't apply there.

## Alternatives rejected

- **A desktop agent using `ext-data-control`.** Mutter offers it, but it lets any client read every copy; the shell already has the clipboard and the focus, so the decision about secrets is made where the facts are.
- **Fetching on paste (promised content).** It would hide transfer time, but needs a Mutter source that reads lazily over D-Bus; two minutes of a small sealed copy on the Hub costs less than a paste that stalls.
- **Clipboard history.** Out of scope: one copy, short-lived, as Apple does.

## Tradeoffs

- A remote copy is offered in one format (files as a URI list, else the image, else the text): Mutter's memory source carries one, and a GJS selection source can't implement `read_async` (GJS doesn't support vfuncs with callback arguments). A Mutter source with several formats lifts this.
- Copies go through the Hub until the peer lane ships: up to 16 MB of ciphertext per copy for at most two minutes.
- The Shell part needs a Shell restart (log-out) to take effect.
