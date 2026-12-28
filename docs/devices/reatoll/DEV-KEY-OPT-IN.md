<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Experimental development-kit key opt-in

## Trust boundary

The reatoll port is `experimental`. Its pre-adoption kit may be signed by a
development key, but that key must never be added to
`/etc/pki/ostree/luma-release.gpg`: the release keyring also verifies Luma OS
commits and summaries. The development key has a separate kit-only trust path.

Development acceptance requires **all** of these conditions:

1. A root:root regular file `/etc/luma/device-kit-dev.conf`, mode `0644`, with
   the exact expected device, `tier=experimental`, and `allow_dev_key=true`.
2. A root:root regular file `/etc/pki/ostree/luma-dev.gpg`, mode `0644`, for
   `kit.json` and `repomd.xml` verification.
3. A root:root regular file `/etc/pki/rpm-gpg/RPM-GPG-KEY-luma-dev`, mode
   `0644`, for RPM, gpgdir, and HTTPS repository verification.

Symlinks, other ownership, and other modes are refused. The signed kit's
`device` must equal the configured `device`; the kit cannot declare its own
tier. Release keys remain mandatory and are always tried first. A
release-signed kit does not need the dev keys and continues to work when this
opt-in is present. Kit metadata must not mix release and development signer
classes.

The private development key stays offline. Neither public nor private dev key
material is shipped in `luma-update` or committed to this repository. Authenticate
the public key through the port maintainer's independent channel; do not take a
key from the unsigned kit itself.

## Explicit operator procedure

This is a runbook for a later authorized staging deployment, not a claim that
these steps have run on the phone. First deploy the rebuilt `luma-update` RPM
so its canonical `luma_update/device_layer.py`, `luma-device-layer` command,
and `luma-device-layer.service` replace the manually placed implementation.
Inventory manual/shadow paths read-only with `rpm -qf`, back them up, and
remove only confirmed unowned copies; the repo does not invent unknown phone
paths or delete them during this source phase.

Then, as root, install the independently authenticated **public** keys and
create the policy (the source paths are operator-local inputs):

```sh
install -o root -g root -m 0644 /operator-input/luma-dev.gpg /etc/pki/ostree/luma-dev.gpg
install -o root -g root -m 0644 /operator-input/RPM-GPG-KEY-luma-dev /etc/pki/rpm-gpg/RPM-GPG-KEY-luma-dev
cat >/etc/luma/device-kit-dev.conf <<'EOF'
device=realme/reatoll
tier=experimental
allow_dev_key=true
EOF
chown root:root /etc/luma/device-kit-dev.conf
chmod 0644 /etc/luma/device-kit-dev.conf
restorecon /etc/luma/device-kit-dev.conf /etc/pki/ostree/luma-dev.gpg /etc/pki/rpm-gpg/RPM-GPG-KEY-luma-dev
luma-device-layer apply --retry
```

The journal must contain `SECURITY:` messages when a development signature is
accepted. Do not reboot into the resulting deployment until the staging-EVR
NEVR and payload-hash verification in `STAGING-DEPLOYMENT.md` passes. A missing
signature, missing key, bad ownership, wrong device/tier, absent opt-in, or
tampered data fails before the transaction.

## Opt-out and limitations

Setting `allow_dev_key=false` prevents new dev-kit verification. After a layer
has already been installed, also edit `/etc/yum.repos.d/luma-realme-reatoll.repo`
to remove the dev URL from `gpgkey`, leaving the release key and
`repo_gpgcheck=1`; otherwise later HTTPS transactions can still trust the dev
key even though the first-boot marker is gone. Then remove the dev public keys
if desired. Advisory update listing can still show a dev repository until that
repo file is corrected; the transaction gate is the authoritative boundary.

The source tests use mocked signer selection plus disposable real GPG keys.
They cover release success, dev rejection without opt-in, dev acceptance with
all prerequisites, wrong device/tier, missing keys, unsafe ownership/symlinks,
tampering, mixed metadata signers, gpgdir import, per-package import, and HTTPS
`gpgkey`. No phone deployment, rpm-ostree transaction, reboot, or hardware
validation has been performed.
