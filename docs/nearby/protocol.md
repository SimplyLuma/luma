# Hand/1: the Luma nearby sharing protocol

Status: draft 1 (2026-11-29). Licence of this text: CC-BY-4.0. Reference implementation: `src/luma-nearby-hand`
(Apache-2.0). Anyone may implement Hand/1 without asking; there are no keys, certificates or registrations to obtain.

Hand/1 moves files, folders, text and links between two devices that can reach each other directly. It sits on a
**session**: an authenticated, encrypted, reliable channel that opens independent ordered byte streams. Discovery,
device identity and the session itself are defined by ADR-059 §2–4 (luma-nearbyd). Hand/1 needs only the properties
in §1, so it runs unchanged over QUIC (the normal case) or over the TLS 1.3 stand-in transport in §8.

The key words MUST, SHOULD and MAY are used as in RFC 2119.

## 1. What the session provides

- `peer_id`: the lowercase hex SHA-256 of the peer's public key (SPKI DER). The session has proved the peer holds it.
- `trust`: what the receiver's trust store says about `peer_id`: `my-device`, `contact`, or `everyone` (unknown).
- Streams: the initiator (sender) opens one **control stream**, then one **item stream** per item transfer. Each is
  reliable and ordered; streams are independent (a slow item never blocks control messages).
- ALPN `luma-hand/1`.

## 2. Framing

The control stream carries **frames**: a 4-byte big-endian length, then that many bytes of UTF-8 JSON (one object,
member `"t"` names the type). A frame MUST NOT exceed 1 MiB. Unknown members MUST be ignored; an unknown `"t"` on
the control stream MUST be ignored. Integers are JSON numbers (sizes up to 2^53).

An item stream starts with one frame (`"t":"item"`), followed by raw item bytes until the stream ends.

## 3. Exchange

```
sender                                   receiver
  ── control: hello ───────────────────▶
  ◀────────────────────────── hello ───
  ── offer ────────────────────────────▶      (receiver: reach check, ask-first card)
  ◀───────────────────────── answer ───      accept | decline | block
  ══ item stream(s): item + bytes ═════▶
  ◀────────────────────── progress ────      (repeated)
  ◀─────────────────────── receipt ────
  ── bye ──────────────────────────────▶
```

### hello (both directions, first frame)

```json
{"t":"hello","v":1,"name":"Ada's laptop","kind":"computer","bridges":{"localsend":"<fingerprint>"}}
```

`name` is self-declared and is shown **unverified** unless `trust` is `my-device` or `contact`. `kind` is `phone`,
`tablet`, `computer`, `tv` or `unknown`. `bridges` (optional) lists the device's other protocol identities so a
receiver lists it once (docs/nearby/bridges.md). A receiver whose reach does not admit the sender (§5) closes the
session after the sender's hello without replying: an unreachable device and a refusing one look the same.

### offer (sender)

```json
{"t":"offer","offer":"9f2c…(32 hex)","items":[
  {"i":0,"kind":"file","name":"IMG_0042.jpg","mime":"image/jpeg","size":2400000,"sha256":"…"},
  {"i":1,"kind":"file","name":"Trip/notes.txt","mime":"text/plain","size":812,"sha256":"…"},
  {"i":2,"kind":"text","mime":"text/plain","size":11,"sha256":"…"},
  {"i":3,"kind":"link","mime":"text/uri-list","size":24,"sha256":"…"}],
 "total":2400847,"preview":{"text":"IMG_0042.jpg and 3 more","thumb":"<base64 PNG ≤ 64 KiB, optional>"}}
```

- `offer` is 16 random bytes in hex, chosen by the sender. Re-sending an offer with the same id after a broken
  session is a **resume** (§4).
- `kind`: `file`, `text`, `link`, `contact` (vCard). A folder is sent as its files with `/`-separated relative
  `name`s. Receivers MUST reject names that are absolute, contain `..`, NUL, or a backslash, and MUST NOT follow
  symlinks when writing.
- `sha256` is the item's full-content SHA-256. The sender MUST hash before offering.

### answer (receiver)

```json
{"t":"answer","offer":"9f2c…","decision":"accept","resume":{"0":1048576}}
```

`decision`: `accept`, `decline` or `block`. A receiver MUST send `decline` on the wire when the person chose block
(the sender is told nothing more) and then refuse that `peer_id` until unblocked. `resume` maps item index to the
byte offset the receiver already holds; missing items start at 0.

### item (sender, first frame of each item stream)

```json
{"t":"item","offer":"9f2c…","i":0,"offset":1048576}
```

followed by bytes `offset … size-1`. One stream per item; a sender MAY run several item streams at once (the
reference runs 4).

### progress (receiver), receipt (receiver), cancel (either), bye (sender)

```json
{"t":"progress","offer":"9f2c…","done":1572864,"total":2400847}
{"t":"receipt","offer":"9f2c…","items":[{"i":0,"status":"saved"},{"i":1,"status":"failed","reason":"integrity"}],"landed":"downloads"}
{"t":"cancel","offer":"9f2c…","reason":"user"}
{"t":"bye"}
```

- Receivers SHOULD send `progress` at least every 1 MiB or 250 ms, whichever is later.
- `receipt` is sent once every accepted item is saved or failed. `status`: `saved`, `failed`. `landed`:
  `downloads` or `app` (the owning app took the item, ADR-052).
- After `cancel` both sides stop; the receiver keeps partial data for resume for 24 hours unless the person
  discarded the transfer.

## 4. Integrity and resume

- The receiver writes each item to a private partial file. When the stream ends at `size` bytes it hashes the whole
  file; on a match it moves it into place, otherwise it deletes it and reports `failed` / `integrity`. A sender MAY
  retry a failed item once with a new offer.
- If the session breaks, the sender reconnects and re-sends the same `offer`. A receiver that already accepted that
  `offer` id from that `peer_id` within 24 hours MUST answer `accept` without asking again, with `resume` offsets
  equal to the bytes it holds. The final hash covers the whole file, so resumed data is checked too.

## 5. Reach and asking

The receiver's reach (who may see and send to this device):

| Reach | Admits |
|---|---|
| `nobody` | no one; the device does not advertise and closes connections before the handshake |
| `my-devices` | `trust = my-device` |
| `contacts` | `my-device` and `contact` |
| `everyone` | anyone; reverts to the previous reach after 10 minutes on phones, tablets and laptops |

- **Ask first** (a switch): when on, offers from contacts show a card (accept / decline / block); it is always on
  while reach is `everyone`. Offers from `everyone` always ask. Offers from `my-device` never ask.
- A blocked `peer_id` is refused at hello in every reach.

## 6. One-time codes

Two devices with no shared key pair with a 6-digit code shown on the receiver for 2 minutes. On luma-nearbyd the code
drives SPAKE2 (RFC 9382) and the confirmed key binds the session (ADR-059 §2.4). The result is session-only unless
the person saves the device as one of theirs or under a contact, which stores its `peer_id`.

Stand-in transport (§8) only: the sender puts `"code": HMAC-SHA256(code, initiator_id ‖ responder_id)` (hex) and
`"save": "" | "device" | "contact"` in its hello; the receiver checks it in constant time, answers with
`"code": HMAC-SHA256(code, responder_id ‖ initiator_id)` in its hello, and allows one guess per code. This proves both sides saw the code but, unlike SPAKE2, allows an
active attacker who records the exchange to guess the code offline; it is acceptable only on the stand-in.

## 7. Landing

Received files go to the owning app's inbox when an ADR-052 app record claims the MIME type for Nearby, otherwise to
`~/Downloads` (XDG download dir), renamed `name (2).ext` on collision. Text and links go to a notification with
Copy / Open; `my-device` links MAY open directly. Every receipt raises a notification naming the sender (marked not
verified when it is not).

## 8. Stand-in transport (until luma-nearbyd sessions land)

TLS 1.3 over TCP, both sides presenting a self-signed certificate whose SPKI hash is the `peer_id`; each side pins the
peer's hash (from trust, discovery or the code exchange) and checks it after the handshake. Each Hand stream is its
own TLS connection: the first byte of a connection is `C` (control) or `I` (item), then the stream's frames. LAN
discovery: UDP multicast `239.255.53.31:53531`, a JSON announce every 2 s while reach ≠ `nobody`:
`{"luma-hand":1,"port":53532,"token":"…","name":"…"}` — `name` only in reach `everyone`; otherwise `token` is
`HMAC-SHA256(account key, floor(unix/900))[:16]` so only devices holding the account key can tell who it is.

## 9. Versioning

`hello.v` is the highest version the sender speaks; peers use the lower of the two. Additions that old receivers can
ignore stay in version 1.
