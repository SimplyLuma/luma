# Luma Android KeyMint HAL

The vendor KeyMint HAL for a Luma Android instance that uses the device's own
TEE through `luma-keymint-broker` (docs/design/keymint-broker.md). It is AOSP's
`kmr_hal` over a Unix socket at `/dev/socket/luma-keymint`, which the runtime
bind-mounts from the broker. It is built into the RCS instance's vendor image in
place of software KeyMint (`scripts/android/android16`).
