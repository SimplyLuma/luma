# luma-keymint-attest (lab)

Proves, without an Android instance, that luma-keymint-broker gives access to the device's
real attestation:
1. honest HAL info (`os_version` 0, because this is a Linux host);
2. Google RKP provisioning, the same calls rkpd makes;
3. an attested EC key signed by the RKP attestation key.

The chain is written leaf first as `certN.der`. HTTPS goes through `curl`. No device ID
attestation is requested.

    ./fetch-aosp.sh && cargo build --release
    luma-keymint-attest /run/luma-keymint/test.sock OUTDIR

The TA accepts HAL info once per boot, so run this on a boot where no Android instance has
started yet.
