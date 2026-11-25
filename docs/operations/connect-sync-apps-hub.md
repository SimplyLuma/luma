# Connect Sync for apps: the device–Hub contract (ADR-057 §5, §8, §10)

The single source both sides implement: the sync service on the device
(`src/luma-connect-sync/luma_connect_sync/apps_api/`) and the Hub
(website repo, `deploy/hub/connect-sync/`, whose README mirrors this file).
Anything here that changes is a contract change: both sides move together.

Conventions are those of wire format 2 (`connect-sync-wire.md`): b64url is
base64url without padding, `lp(…)` is length-prefixed concatenation, `mac`
is HMAC-SHA256, canonical JSON is sorted keys without spaces. Times are unix
milliseconds unless a field says seconds. Days are UTC dates, `YYYY-MM-DD`.

## 1. Publisher identity and the owner

An app's **owner** names its publisher. For a Flatpak:

```
owner = "flatpak:" ‖ first 32 hex of SHA-256(lp(remote URL, fpr₁, fpr₂, …))
```

- `remote URL` is the publisher's Flatpak remote as it registered it, with
  trailing `/` removed (`rstrip('/')`).
- `fprᵢ` are the **primary-key** fingerprints of the approved publisher keys:
  40 hex digits, uppercase, sorted, without duplicates. Subkey fingerprints
  never enter the owner, so a publisher can rotate signing subkeys without
  orphaning its zones.

The Hub computes the owner when the developer applies (from the remote URL and
the keys it registers) and publishes it in the registry (§2). Devices never
compute an owner from a local remote's configuration: they take it from the
registry entry whose keys verify the deployed commit (§1.1).

### 1.1 How a device decides who an app is

1. The portal names the caller (`XdpAppInfo`) and passes the app ID and the
   caller's pidfd. The service checks the pidfd itself: the process is alive
   before and after it reads `/proc/<pid>/root/.flatpak-info`, and that file
   names the same app ID. From it the service takes `app-path` and
   `app-commit` (the commit the instance runs).
2. The installation is the one `app-path` lies in: `/var/lib/flatpak`
   (system) or `$XDG_DATA_HOME/flatpak` (user). The service reads the commit
   object `repo/objects/<2>/<62>.commit` of that installation, checks that
   SHA-256 of its bytes is `app-commit`, and reads its detached metadata
   (`.commitmeta`, key `ostree.gpgsigs`).
3. The commit's metadata must bind it to the app: `ostree.ref-binding`
   contains a ref `app/<app ID>/<arch>/<branch>`, or, for a commit without a
   ref binding, `xa.metadata` names `[Application] name=<app ID>`.
4. A signature counts only when it is a valid OpenPGP signature over the
   commit object's bytes by a valid, unrevoked, unexpired, signing-capable
   key, primary or a subkey bound to that primary. The *primary* fingerprint
   is the one compared with the registry.
5. **Approved:** a registry entry with `app` = the app ID whose `keys`
   contain that primary key and whose `state` is `approved`. The app's owner
   is that entry's `owner`.
6. **Not approved:** the commit is validly signed (by a key in some registry
   entry for another app ID or another publisher, or by a key in the
   installation's own trusted keyring for the commit's origin remote), but no
   approved entry matches. Its local data is kept under `key:<primary fpr>`
   until approval and moved to the approved owner's mirror then.
7. **Unverified:** no valid signature at all (an unsigned commit, a local
   build, a keyless `.flatpak` bundle, a remote with `gpg-verify=false`).
   Nothing is stored.

The remote URL and `gpg-verify` in the local remote configuration are never
proof of anything. They are user-writable text.

## 2. The signed app registry

- **Where:** `https://dl.simplyluma.com/sync/apps/v1/registry.json` and
  `https://dl.simplyluma.com/sync/apps/v1/registry.json.minisig`. Plain GET,
  no cookies, no token, no query string: every device reads the same files,
  so fetching them says nothing about which apps a device runs.
- **Signature:** minisign, prehashed Ed25519 (`ED`, BLAKE2b-512 of the file),
  by the Luma registry key, verified before a byte of the body is parsed
  (the same verifier as the Depot catalogue, `depot_signature.py`). The
  trusted comment is `registry:<version>`. The public key ships in the
  device package at `/usr/share/luma-connect-sync/registry.pub`; a root-owned
  `/etc/luma-connect-sync/registry.pub` that no one else can write replaces it
  (test devices, a private deployment). Tests use a throwaway key, and the
  production key is created by the release owner.
- **Size:** at most 8 MiB; more is refused.
- **Body** (canonical JSON not required; the signature covers the exact bytes):

```json
{
  "schema": 1,
  "version": 412,
  "issued_at": 1795000000000,
  "expires_at": 1796209600000,
  "apps": [
    {
      "owner": "flatpak:0f3c…(32 hex)",
      "app": "io.github.nmcmil.OpenLator",
      "keys": ["<b64url of a binary OpenPGP transferable public key>", "…"],
      "state": "approved",
      "purge": false,
      "labels": ["saves", "library"],
      "limits": {"record_bytes": 100000000, "asset_bytes": 1000000000, "zones": 16, "records": 100000,
                 "transit_bytes": 2000000000, "relay_bytes_month": 10000000000,
                 "writes_per_hour": 120, "upload_bytes_per_hour": 20000000},
      "changed_at": 1794990000000
    }
  ],
  "tokens": {
    "issuer": "hub.simplyluma.com",
    "keys": [{"id": "<hex SHA-256 of the SPKI DER>", "spki": "<b64url SPKI DER, RSASSA-PSS 2048>",
              "not_before": 1794000000000, "not_after": 1797000000000}]
  }
}
```

- `version` grows by one at every publish. `expires_at` = `issued_at` + 14
  days; the Hub re-signs daily even when nothing changed.
- `state` is `approved`, `suspended` or `revoked`. Applications in `applied`
  or `declined` are not listed. A `revoked` entry stays listed with
  `purge: true` for at least 400 days, so a device that was offline still
  purges.
- `keys` carry the full public key material of each approved primary key
  with its subkeys, so devices verify commits without any keyserver.
- `limits` are the reviewed per-app limits (ADR-057 §5 defaults unless the
  reviewer changed them). Storage and transfer limits may be raised up to
  the account-wide caps (`record_bytes` and `asset_bytes` 5 GB, `zones` 256,
  `records` 10,000,000, `transit_bytes` 10 GB, `relay_bytes_month` 50 GB).
  `writes_per_hour` (default 120) and `upload_bytes_per_hour` (default
  20,000,000) are per app per device (ADR-057 §5.2) and may only be lowered;
  the per-app bursts scale with them (600 writes and 256 MB at the
  defaults). The Hub refuses to publish a value above its cap or below 0; a
  device clamps anything above a cap to the cap and fills a missing field
  with the default (`tests/vectors/apps-registry/limits.json`). A lowered
  limit applies on a device at its next registry refresh.
- At most one entry per (`owner`, `app`). An `app` may appear under several
  owners (only the approved one syncs).

### 2.1 Device rules

- Refuse, and keep the previous registry, when: the signature fails, the
  trusted comment's version differs from the body's, `schema` isn't 1,
  `version` is lower than the highest version this device has accepted under
  the same registry key (never lower than the registry it keeps), the top
  level is malformed, or `expires_at` has passed.
- An app entry, a publisher key or a token key the device can't read is
  skipped on its own, never the file: an entry whose keys it can't read
  still applies its `state` and `purge`, so revocations always arrive. The
  Hub must still never publish what devices can't read (v4 OpenPGP keys
  only, until devices say otherwise).
- A device that has no valid, unexpired registry treats **every** app as
  `not-approved`: calls work locally and writes wait in the outbox.
- Refresh every 6 hours (±10 % jitter), and at once when the wait hint (§3)
  names another version.
- Leaving `approved` (to `suspended` or `revoked`) stops the app at once on
  the device: no sends, no fetches, the outbox is dropped, `GetStatus`
  answers `revoked`. With `purge`, the device deletes the app's zones on the
  Hub and its own mirror through the app directory (ADR-057 §1.5), but only
  once two verified registries of different versions, whose `issued_at`
  are at least 12 hours apart, both list the entry with `purge`; a registry
  in between without it starts the count again. Until then the data stays.
  The Hub can't find an app's zones itself.

## 3. The change hint

`GET /api/sync/v1/wait?after=N&timeout=S&registry=V` (member request, as
today) answers `{"seq": <int>, "registry": <int>}` once `seq > N` **or** the
current registry version `≠ V`, or when `S` seconds pass. Devices that don't
send `registry` get the old behaviour; the answer always carries `registry`.

## 4. App tags, zones and quotas on the Hub

- An app zone is created with `PUT zones/{id}` and `owner` set to the app's
  tag: `t` followed by 32 hex digits (ADR-057 §2.3). The Hub treats any zone
  whose owner matches `^t[0-9a-f]{32}$` as an app zone. It never learns which
  app a tag is.
- Per account: at most 256 distinct app tags; app zones together at most half
  of the account's resident allowance (5 GB of 10 GB on `free`).
- Per tag, the Hub enforces the **ceiling** of the registry: the largest
  `limits` value any listed `approved` entry has for that field (at least the
  §5 defaults). Devices enforce each app's exact `limits` first. A device
  that lies about tags can't exceed the account's own allowances.
- Over a limit the Hub answers `413 {"code": "quota", "allowance": A}`, with
  `A` one of `app_record_bytes`, `app_asset_bytes`, `app_zones`,
  `app_records`, `app_tags`, `apps_total`, `account`, or
  `{"code": "server_full"}` while free space is under the reserve.
- Record rows carry `updated_at`, the Hub's receive time. Devices clamp any
  version time inside a record to at most `updated_at` + 60 s (ADR-057 §3.5).
- Devices coalesce writes per record (ADR-057 §2.4): one record write per
  record per cycle at most, whatever number of app calls made it; a chain of
  unsent writes leaves as one version.
- The Hub's existing per-device limits (600 writes and 50 MB an hour) stay;
  the device keeps system zones at least half of them.
- Metering per account per day (ADR-057 §8.2) counts app zones in the
  account's resident bytes; it is never split by tag.

## 5. Anonymous tokens (RFC 9578 type 0x0002)

- Blind RSA 2048, **RSABSSA-SHA384-PSS-Deterministic** (RFC 9474 §4: SHA-384,
  MGF1-SHA-384, salt length 48, no message randomizer).
- `TokenChallenge` = {`token_type` 0x0002, `issuer_name`
  `"hub.simplyluma.com"`, `redemption_context` empty, `origin_info`
  `"sync-metrics"`}, encoded as in RFC 9577 §2.1.
  `challenge_digest` = SHA-256 of that encoding.
- `token_key_id` = SHA-256 of the key's SPKI DER = the registry's `id`.
- **Issuance:** `POST /api/sync/v1/metrics/tokens`, a signed member request
  (wire format 2, "Request signature"), body
  `{"requests": ["<b64url TokenRequest>", …]}`. Each TokenRequest is
  `token_type (2) ‖ truncated_token_key_id (1) ‖ blinded_msg (256)`. Answer
  `{"key_id": "<hex>", "responses": ["<b64url blind_sig (256)>", …],
  "remaining": <int>}` in request order.
- Every device asks for **exactly 64** tokens per UTC day in one request,
  whatever it needs, so the count says nothing about how many apps it runs;
  it discards the unused ones at the end of the day. The Hub refuses more
  than 64 per device per day (`429 {"code": "tokens_exhausted"}`) and a
  request of any other size (`400`).
- The Hub keeps only the per-device daily count of issued tokens, never the
  blinded messages or signatures.
- **Key consistency:** the device blinds only to a key listed in the current
  verified registry and valid now, and checks every blind signature
  (RFC 9474 `Finalize` verifies) before it keeps a token. A response under
  any other key is refused and nothing is reported with it. This is what
  stops the Hub giving one device its own key.
- **Key rotation the device accepts:** a token key is used only when it has
  been listed in a verified registry for at least 7 days (first seen on that
  device), is valid for at least 30 days from `not_before` to `not_after`,
  and at most two token keys are valid at once. A new key must overlap the
  last key the device used (`not_before` ≤ that key's `not_after`). The Hub
  therefore rotates at most monthly, publishes each key at least 7 days
  before devices may use it, and overlaps consecutive keys. A device that
  has no usable key reports nothing that day.

## 6. The daily report

- `POST https://hub.simplyluma.com/api/sync-metrics/v1/report`, outside
  `/api/sync/v1/`: no bearer token, no device signature, no cookies.
- `Authorization: PrivateToken token="<b64url Token>"`, the Token being
  `token_type (2) ‖ nonce (32) ‖ challenge_digest (32) ‖ token_key_id (32) ‖
  authenticator (256)` (RFC 9577 §2.2).
- `Content-Type: application/json`, at most 16 KiB. **Report v2** (the v1
  report with exact usage numbers is withdrawn: the Hub can compute those
  numbers per device and app tag from what it stores, so a report could be
  matched to its device and the app's tag to its account; review C1):

```json
{
  "v": 2,
  "day": "2026-11-24",
  "owner": "flatpak:0f3c…",
  "app": "io.github.nmcmil.OpenLator",
  "context": {"class": "computer", "arch": "x86_64", "app_version": "1.4.2", "luma_version": "44.2026w48"},
  "estimate": {"field": "record_bytes", "bucket": 7},
  "health": {"conflicts": 0, "siblings_resolved": 0, "too_many_siblings": 0, "held_writes": 0,
             "refusals": {"rate_calls": 0}, "errors": {"invalid": 0}},
  "reads": {"FetchChanges": 9, "GetStatus": 3}
}
```

**Usage is estimated, never reported.** Each report carries one usage
quantity, picked uniformly at random from the ten below, as a log-4 bucket
through k-ary randomized response with ε = 2:

- Quantities (`estimate.field`): `record_bytes` and `asset_bytes` (resident
  peak of the day), `records`, `assets`, `hub_up_bytes`, `hub_down_bytes`,
  `writes` (Hub writes after coalescing), `outbox_bytes` (peak),
  `write_calls` (calls that write: Save, Delete, PutAsset, RemoveAsset,
  Lease, Release, ResolveSiblings, DeleteZone), `latency_s` (median time
  from a remote write to its arrival on this device, from the day's
  histogram).
- Bucket of a value q: 0 when q ≤ 0, else min(15, 1 + ⌊log₄ q⌋); 16 buckets.
- Randomized response: the true bucket with probability
  p = e^ε / (e^ε + 15) ≈ 0.330, each other bucket with
  q = 1 / (e^ε + 15) ≈ 0.0447.
- **The Hub's estimator**, per (app, day, cell, field) with n reports and
  c_j reports in bucket j: the estimated number of devices in bucket j is
  (c_j − n·q) / (p − q). Distributions (medians, high percentiles, totals
  from bucket midpoints) come from these estimates; with n reports per field
  the standard error per bucket is about √(n·q(1−q)) / (p − q), so fields
  need on the order of hundreds of devices for useful precision. No report
  is more than e^ε ≈ 7.4 times likelier to come from any one device than
  from another, whatever the Hub knows per device and tag.

**Health that the Hub can't observe is exact:** `conflicts` (stale writes the
device answered or kept both, locally), `siblings_resolved`,
`too_many_siblings`, `held_writes`, `refusals` answered to the app's calls
(not the send budget's `rate_writes`/`rate_bytes`, which shape what the Hub
sees), `errors`, and `reads` (calls answered from the device's copy only).
None of them corresponds to a Hub request.

Field rules (the Hub answers `400` for anything else; unknown fields are refused):

| Field | Rule |
| --- | --- |
| `v` | 2 |
| `day` | a UTC date from today − 7 to today |
| `owner`, `app` | an entry of the current registry (any state); otherwise `404` |
| `context.class` | `computer`, `handheld` or `tv` |
| `context.arch` | `x86_64` or `aarch64` |
| `context.app_version` | `^[0-9A-Za-z.+~_-]{1,64}$` |
| `context.luma_version` | the release base and ISO week, `^[0-9A-Za-z]{1,16}(\.[0-9]{4}w[0-9]{2})?$` |
| `estimate.field` | one of the ten quantities above |
| `estimate.bucket` | an integer from 0 to 15 |
| every count | an integer from 0 to 2⁵³ − 1 |
| `reads` keys | `GetStatus`, `Subscribe`, `FetchChanges`, `Get`, `List`, `OpenAsset`, `RequestAsset`, `PinAsset`, `EvictAsset` |
| `refusals` keys | `record_bytes`, `asset_bytes`, `zones`, `records`, `outbox_bytes`, `transit_bytes`, `relay_bytes_month`, `apps_total`, `rate_calls`, `in_flight`, `leases`, `rerequests`, `held_bytes`, `open_bytes` |
| `errors` keys | `invalid`, `too_large`, `bad_descriptor`, `timed_out`, `not_found`, `refused`, `quota`, `rate_limited`, `failed` |

- Answers: `204` taken, `409 {"code": "spent"}` token already redeemed,
  `401 {"code": "bad_token"}` (malformed, wrong challenge, unknown or expired
  key, signature fails), `404 {"code": "unknown_app"}`, `400` malformed,
  `413` too large.
- The token is spent whatever the body's fate after the token checks pass,
  so a rejected body can't be retried with the same token.
- Spent token nonces are kept per key until the key's `not_after` + 8 days.
- **Device side:** one report per approved app it ran that day, each at its
  own random time in the following 24 hours, each on a fresh connection,
  never together with a sync request or another app's report. Reports found
  more than ten minutes overdue (the device slept) each get a new random
  time over the next 24 hours, so a waking device doesn't send them as a
  burst. A report that fails with `409`, `401` or `404` is dropped; a
  network failure retries with a new token later (up to day + 7).
- **What still links reports:** the device's IP address (policy below), and
  that one device sends the reports of several apps within a day; the
  random times only blur the second. Neither links an app to an account.

## 7. What the Hub keeps from reports

- No report rows. Each report is folded into per-(app, day, cell)
  aggregates, where the cell is (class, arch, app_version, luma_version):
  per estimate field the 16 bucket counts (from which the estimator above
  gives distributions), summed `health` counts, `refusals`, `errors` and
  `reads`, and the count of reports, which is the number of active devices
  that day. Usage figures in the views are estimates and say so.
- Views: daily active devices and device-days over a range (not a monthly
  distinct count: reports can't be linked across days). Any cell with fewer
  than 10 devices is merged into "other", with complementary suppression so
  that no small cell can be recovered by subtraction. Luma staff see every
  app; a developer sees their own apps only.
- **IP addresses:** the metrics endpoint must not log, store or rate-limit
  by client address beyond the memory of one connection. Until reports go
  through a third-party relay (an OHTTP gateway), unlinkability from the
  device's address rests on that policy, not on cryptography.

## 8. Tests both sides keep

- Device: `src/luma-connect-sync/tests/test_apps_api*.py` against
  `tests/fake_hub.py`, which implements every route in this file.
- Hub: `deploy/hub/connect-sync/*.test.mjs` with the same vectors:
  `tests/vectors/apps-registry/` (a signed registry and its test key) and
  `tests/vectors/privacy-pass/` (a key pair, a TokenRequest, the blind
  signature and the finalized Token), generated by
  `tests/make_apps_vectors.py`.
