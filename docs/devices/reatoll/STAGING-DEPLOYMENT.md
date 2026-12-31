<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Local staging EVR and deployment verification runbook

## Status and trust boundary

This runbook assigns a distinct EVR to **every local binary and source RPM at
build time**, without editing any source `Release:` field. It then provides
fail-closed preflight and post-deployment checks for:

- old NEVR == new NEVR (rejected before deployment);
- installed NEVR != the intended candidate (rejected);
- old and new installed NEVR being identical (rejected as a no-op);
- installed RPM payload SHA-256 digests, modes, and symlink targets;
- stale `/etc` paths that must remain absent after deployment and reboot;
- backup files/symlinks and their hashes/modes that must remain readable in `/var`.

No command in this document has been run against the phone. Actual
`rpm-ostree` `/etc` three-way-merge behavior and scriptlet-`/var` persistence
remain explicit hardware/deployment gates. Synthetic models are evidence about
the checks, not evidence about the phone.

## 1. Build with a staging EVR

The PATH wrapper in `scripts/packages/staging-rpmbuild/rpmbuild` appends
`^staging.<id>` to the builder's `dist` macro. For example, a source release of
`9.luma.1%{?dist}` becomes `9.luma.1.fc44^staging.<id>` on Fedora 44. The caret
sorts above the installed build and below the next real release; it is not a
new merge-assigned source release. Staging ids use dot-separated alphanumeric
segments because RPM rejects `-` in `Release`. The wrapper refuses
caller-supplied `dist`
macros and any built RPM lacking the exact staging suffix.

Calls through `run-in-rpm-builder.sh` delegate automatically when
`LUMA_STAGING_ID` is set. The container helper rewrites only scratch
`SPECS/*.spec` copies with the same `%{?dist}^staging.<id>` suffix, records the
shared RPMs inside the build environment, and merges the manifest only after a
successful build. Direct-builder mode uses the same scratch-spec mechanism so
no second suffix is applied. Source specs are never rewritten, and failed or
partial container builds are not merged.

Use one staging id and one manifest for all local packages, including `diag`,
`qcom-efsd`, and `luma-reatoll-platform`:

```sh
REPO=/path/to/luma
WORK=/var/tmp/luma-staging
STAGE=phase2.20261225.01
install -d -m 0700 "$WORK"
sha256sum "$REPO"/packaging/rpm/*.spec >"$WORK/specs.before"

LUMA_STAGING_ID=$STAGE "$REPO/scripts/packages/run-staging-build.sh" \
  "$WORK/manifest.json" \
  "$REPO/scripts/mobile/build-diag-reatoll.sh" "$WORK/diag"

LUMA_STAGING_ID=$STAGE "$REPO/scripts/packages/run-staging-build.sh" \
  "$WORK/manifest.json" \
  "$REPO/scripts/mobile/build-reatoll-platform.sh" "$WORK/platform"

# Repeat with each other approved local builder and a distinct output directory.
# Builders with identity assertions must compare against the actual staged RPM
# identity, never a hardcoded release-build NEVRA.

sha256sum "$REPO"/packaging/rpm/*.spec >"$WORK/specs.after"
diff -u "$WORK/specs.before" "$WORK/specs.after"
```

The wrapper requires an explicit `_topdir`, the real `rpmbuild`, `rpm`,
`rpm2cpio`, and `cpio`. It records binary/source RPM identities and SHA-256
digests plus extracted payload file hashes/modes in `manifest.json`. It never
edits a spec and never publishes or installs anything. A failed build or identity check
leaves the deployment unauthorized.

Assemble an offline staging rpm-md repository using the approved repository
builder and a **local staging key only**. Do not run the release publishing
script, do not sign with the Luma OS Release key, and do not publish the
repository. A development kit additionally needs the separate opt-in in
`DEV-KEY-OPT-IN.md`.

## 2. Preflight on the authorized target

Run this only in the later authorized staging window. `snapshot` queries the
currently installed RPM database and refuses every candidate whose name, epoch,
version, and release already equal the installed EVR:

```sh
VERIFY="$REPO/scripts/packages/verify-staged-deployment.py"
python3 "$VERIFY" snapshot "$WORK/manifest.json" \
  --root / --dbpath /usr/lib/sysimage/rpm \
  --output "$WORK/before.json"
```

A new package may be absent before installation. An already-installed identical
NEVR is an error, not a reason to use `dnf reinstall` or to assume an override
will replace it. The snapshot also pins the manifest digest so a different
candidate cannot be substituted later.

Perform the reviewed `luma-device-layer`/`rpm-ostree` transaction using the
offline staging repository. Do not reboot yet.

## 3. Capture migration evidence before reboot

The platform and rmtfs `%post` migrations back up allow-listed stale files and
then unlink the exact backed-up inodes. Their backup root is
`/var/lib/luma-reatoll-migration/{platform,rmtfs}/<stamp>-<pid>` **in the
scriptlet environment**.

While that same scriptlet root is still accessible, hash each backup tree with
its deployment-absolute destination:

```sh
python3 "$VERIFY" hash-tree /var/lib/luma-reatoll-migration/platform/STAMP-PID \
  --destination /var/lib/luma-reatoll-migration/platform/STAMP-PID \
  --output "$WORK/platform-backup.json"
python3 "$VERIFY" hash-tree /var/lib/luma-reatoll-migration/rmtfs/STAMP-PID \
  --destination /var/lib/luma-reatoll-migration/rmtfs/STAMP-PID \
  --output "$WORK/rmtfs-backup.json"
```

Replace `STAMP-PID` with the actual generated directory name; do not guess it.
The hash manifest contains deployment paths, not operator host paths.

**Blocker:** rpm-ostree does not guarantee that scriptlet-time `/var` is the
same persistent `/var` visible after boot. If the scriptlet root cannot be
inspected to capture these manifests, or the backup is not visible in the
staged/booted root, mark `/var` persistence **UNVERIFIED** and stop. Do not
claim durable migration. The maintainer-approved fallback is a packaged
first-boot oneshot in the persistent deployment environment; it has not been
selected or deployed here.

## 4. Verify the staged deployment

Find the staged deployment root from `rpm-ostree status --json` using its
`osname`, `checksum`, and `serial`, then run:

```sh
python3 "$VERIFY" verify "$WORK/manifest.json" \
  --before "$WORK/before.json" \
  --root "$STAGED_ROOT" --dbpath /usr/lib/sysimage/rpm \
  --require-absent /etc/systemd/system/luma-boot-logger.service \
  --require-absent /etc/systemd/system/luma-wifi-mac.service \
  --require-absent /etc/systemd/system/luma-cal-stage.service \
  --require-absent /etc/rmtfs.service.d/10-oppostanvbk.conf \
  --require-payload "$WORK/platform-backup.json" \
  --require-payload "$WORK/rmtfs-backup.json"
```

This checks the intended NEVR transition, every candidate payload hash/mode,
stale path absence, and every recorded backup hash/mode/symlink target. Missing backups,
empty manifests, changed manifests, re-materialized stale files, and payload
mismatches all fail. Only after this passes may the operator authorize reboot.

## 5. Reboot verification and negative control

After the authorized reboot, repeat `verify` with `--root /` and the same
`before.json`, manifest, absence list, and backup manifests. Then run
`snapshot` again with the same candidate. It **must fail** because the installed
NEVR now equals the candidate; that negative control proves the no-op detector
is live:

```sh
if python3 "$VERIFY" snapshot "$WORK/manifest.json" \
     --root / --dbpath /usr/lib/sysimage/rpm \
     --output "$WORK/unexpected.json"; then
  echo 'ERROR: same-NEVR negative control unexpectedly passed' >&2
  exit 1
else
  echo 'expected: same-NEVR redeployment refused'
fi
```

## 6. Synthetic persistence models actually implemented

`tests/unit/test_luma_staging.py` executes the same transition and payload code
against temporary roots. It proves:

- persistent backup `/var` plus absent stale `/etc` passes;
- ephemeral scriptlet `/var` fails with missing backup payloads;
- re-materialized `/etc` content fails even when backups survive;
- backup tampering and empty manifests fail;
- old NEVR == new NEVR is rejected before migration;
- a correct old -> staging NEVR transition and payload hashes/modes pass;
- payload content or mode tampering fails;
- the build wrapper changes `dist` while leaving the source spec byte-identical.

Run them with:

```sh
cd "$REPO"
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest -v tests/unit/test_luma_staging.py
```

The actual phone gates remain: scriptlet `/var` identity and backup readability,
`/etc` three-way-merge deletion persistence across deployment and reboot,
usr-merge compatibility, the real rpm-ostree transaction, and all hardware
checks. They are **pending**, not passed.
