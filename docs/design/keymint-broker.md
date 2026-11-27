# KeyMint broker: the device's TEE for an Android instance

Status: in progress. Required by ADR-056 §3. Code: `src/luma-keymint-broker`, probe:
`tests/android/attestation-probe`.

## Problem

Play Integrity grants `MEETS_BASIC_INTEGRITY` on Android 13 and later only when
the key attestation root of trust is provided by Google. Luma's Android images
run software KeyMint (`android.hardware.keymaster@4.0-service`).

Measured on 2026-11-23 with the attestation probe in a Luma VM, x86_64 images
(Lineage 20, SDK 33):
- chain root: `Android Keystore Software Attestation Root`;
- attestation and KeyMint security level: `software`; `FEATURE_HARDWARE_KEYSTORE`: false;
- root of trust: all-zero boot key, unlocked, unverified.

Phones already carry a Google-rooted attestation key in their TEE. The task is to let
one Android instance use that TEE without letting it change what the TEE reports.

## Design

```
 Android instance                          host (Luma)                       secure world
 ┌──────────────────────────┐   socket    ┌───────────────────────┐  tipc   ┌────────────────┐
 │ keystore2, rkpd          │  u32-BE     │ luma-keymint-broker   │  /dev/  │ KeyMint TA     │
 │ KeyMint HAL (kmr_hal,    │──framed────▶│  policy (opcode)      │──trusty─▶ (kmr-ta)       │
 │ MessageChannel)          │  kmr-wire   │  backend: trusty|qtee │  -ipc-  │ storage, RKP   │
 └──────────────────────────┘             └───────────────────────┘  dev0   └────────────────┘
```

- **One wire protocol.** The broker and its instances use AOSP's KeyMint wire
  format (`system/keymint/wire`): CBOR `PerformOpReq` and `PerformOpRsp`, length-framed
  exactly as `kmr_hal::MessageChannel` frames them. Every IKeyMintDevice,
  IRemotelyProvisionedComponent, ISharedSecret and ISecureClock call has a defined
  encoding, so the broker routes on the opcode and never parses key material.
- **One instance HAL.** AOSP's Cuttlefish guest KeyMint HAL
  (`device/google/cuttlefish/guest/hals/keymint/rust`) already runs `kmr_hal` over
  `MessageChannel` to a host. Luma's HAL is that HAL with a Unix socket in place of
  `/dev/hvc11`. It registers the four AIDL services and has no TEE-specific code. It
  is built into the RCS instance's vendor image instead of software KeyMint.
- **Per-TEE backends in the broker.** A backend takes one request and returns one
  complete response:
  - `trusty`: Pixel 9 and Pixel 9 Pro Fold. Stock Android runs AOSP's
    `android.hardware.security.keymint-service.rust.trusty` (KeyMint v5, RPC v3) against
    the Rust KeyMint TA on port `com.android.trusty.keymint`, so the TA already speaks
    kmr-wire. The backend is a passthrough over the kernel's tipc device, with the TA's
    chunked responses reassembled. Luma's zumapro kernel has `drivers/tee/trusty`
    (`CONFIG_TRUSTY=y`) and the DT node.
  - `qtee`: FP6. Qualcomm's KeyMint TA speaks a proprietary protocol to Qualcomm's own
    HAL. The backend runs that HAL from the FP6 vendor image in a contained Bionic
    process over the upstream QCOMTEE driver, reusing the
    `fp6-fingerprint-qsee-bridge` transport, and translates kmr-wire to its AIDL calls.
  - `mtk`: Titan 2 Elite. Same shape as `qtee` (vendor HAL over the MediaTek TEE driver).
    Not started.
- **Policy** (`src/policy.rs`). The broker can't set what the TEE attests:
  - `SetBootInfo` and `SetAttestationIds` are refused, because the bootloader and the
    factory set them;
  - `DestroyAttestationIds` and `DeleteAllKeys` are refused, because the TEE is shared
    and those changes are irreversible or device-wide;
  - `SetHalInfo`, `SetHalVersion`, `EarlyBootEnded` and `SetAdditionalAttestationInfo`
    reach the TA once per boot, carrying the instance's own OS version, patch levels and
    APEX module hash. Android 16's keystore2 sends the module hash at start-up and stops
    the boot if KeyMint refuses it. Identical repeats are answered locally, and different
    values are refused, so a mainline module update in the instance needs a phone reboot
    before keystore2 starts again;
  - everything else is forwarded unchanged.
- **Access.** One socket per instance, with the peer UID checked. The RCS instance is
  the only one given a socket.
- **RKP.** IRemotelyProvisionedComponent passes through, so the instance's `rkpd`
  provisions attestation keys from Google's RKP service as stock Android does. The CSR
  carries the device's own DICE chain.

## Pixel 9 / Fold: what must be true

1. The tipc device appears (`/dev/trusty-ipc-dev0`), and `luma-keymint-broker probe`
   gets `getHardwareInfo` from the TA. Read-only.
2. Trusty secure storage is served. Stock runs
   `storageproxyd -d /dev/trusty-ipc-dev0 -r /dev/sg1 -p /data/vendor/ss -t ufs
   -f 0:<trusty_userdata> -f persist/0:<trusty_persist> -m <trusty_userdata>`.
   The KeyMint TA keeps its state in that storage. The host runs AOSP's `storageproxyd`, built for Linux as
   `src/luma-trusty-storageproxy`, and needs the UFS RPMB well-known LUN exposed as an
   SG device.
   **Before the first run, take a read-only backup of `trusty_persist` and
   `trusty_userdata`.** Use the same partitions as stock and never point them at fresh
   files, or the storage service can treat the mismatch as tampering.
3. A generated key in the instance chains to a Google root, with the root of trust
   reporting `device_locked=false` and `verified_boot_state=unverified` (orange).
   That is the honest state of a Luma Pixel. The attestation probe checks it.

## Result: Pixel 9 (2026-11-24)

Pixel 9 (tokay), RAM-booted on luma-tokay-arm2 (`CHR_DEV_SG`, boot patch level from the build month), with
`luma-trusty-storageproxyd` on the stock partitions and `luma-keymint-broker serve`, driven by
`tests/keymint/attest-host`:

- Google RKP provisioned an attestation key (4-certificate chain).
- An attested EC key chained to `Key Attestation CA1, Google LLC` (verified with OpenSSL). Security level TEE;
  root of trust `deviceLocked=false`, `verifiedBootState=unverified`; boot and vendor patch level 2026-11-01.
- The trusty_persist, trusty_userdata and persist partitions were unchanged by these operations.

What it took:
- Secure storage needs the stock `/data/vendor/ss` layout: `0` is a symlink to trusty_userdata, `persist/0`
  a symlink to trusty_persist, and `persist/nsp` an empty file (as on the stock persist partition).
  Without it the proxy returns empty reads and the TA reports its filesystems corrupted.
- The boot image has to carry a valid boot patch level. Without one the bootloader reports `20000000`, and
  Google's RKP server rejects the CSR as an invalid date.

## FP6 (QTEE)

What already exists:
- The upstream QCOMTEE driver (`/dev/teeN`) and Luma's QSEEComCompat work reach Qualcomm's signed `keymaster64` service. UID 151, selector 150 completed KeyMint client-version and shared-HMAC setup (`docs/research/fp6-fingerprint-backend.md`).
- On 2026-08-28 a stock-vendor container ran exact stock `qseecomd`, Qualcomm KeyMint and `keystore2` to publication, using only the unprivileged `/dev/tee0`. It had no RPMB, modem, audio, GPU or block devices (`fp6-stock-android-container-plan.md`, gate C1).

Qualcomm's KeyMint TA protocol is unpublished, and only Qualcomm's HAL speaks it. So the
`qtee` backend does not implement the protocol. It runs the stock HAL in a confined
**vendor enclave**:

1. The enclave is a minimal FP6 stock-vendor container: servicemanager, `qseecomd` and
   `android.hardware.security.keymint-service-qti`, with `/dev/tee0` only. This is the C1
   gate's boundary.
2. In the enclave, a `kmr-wire → AIDL` adapter listens on the broker's socket. It decodes
   each `PerformOpReq` with `kmr_wire`, calls the matching `IKeyMintDevice`,
   `IRemotelyProvisionedComponent`, `ISharedSecret` or `ISecureClock` method, and encodes
   the result as a `PerformOpRsp`. `kmr_hal` already holds the AIDL↔wire type conversions
   for the opposite direction.
3. The broker treats the adapter's socket as its backend, with the same policy. The RCS
   instance and its HAL are identical to the Pixel's.

Constraints:
- The FP6 vendor binaries are Qualcomm/Fairphone proprietary. They come from the phone's
  own vendor partition at install time and are not redistributed in a Luma image.
- `qseecomd` owns the RPMB and time listeners for every QSEE app, including the
  fingerprint TA. The enclave must coordinate with `fp6-fingerprint-*` and can't run
  beside another listener owner.
- A successful global Gatekeeper reset retires `keymaster64` until the next boot (v94–v96).
  The enclave never sends Gatekeeper resets.

## Not in scope

- StrongBox (Titan M2 through `citadeld`). TEE attestation is enough for Basic
  Integrity.
- Gatekeeper, Weaver, Secretkeeper.
