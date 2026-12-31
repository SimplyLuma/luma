<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# reatoll maintainer actions and external blockers

**Status: NEEDS MAINTAINER DECISION for the external items below.** Round 2
and remediation phase 1 changed only the local source tree and index. They
did not create commits, push, retarget or create branches/PRs, change
external kits/initramfs/phone state, or rewrite Git history.

## PR #702 — device port

Observed read-only on 2026-12-24:

- State `open`; head `d8d38e2c42811d7043d4c02eda3cdef6754ce1f0` on
  `device/realme-reatoll`; base `main`.
- The exact upstream branch `devices/reatoll` was absent.
- The round-2 edits are not claimed to be contained in that observed head.

Required maintainer action: create `devices/reatoll` from the approved base,
retarget or recreate PR #702 against it following `docs/devices.md`, and replace
the stale external PR text with the evidence-limited
[PR-BODY-DRAFT.md](PR-BODY-DRAFT.md). Do not merge old affected commits back
after any separately authorized C4 rewrite.

## PR #12 — kernel

Observed read-only on 2026-12-24:

- State `open`; head `de8a43a0f14dd841f3d0190df5801f67817e1e0a` on `sm7125`;
  base `luma-7.2`.
- The exact `sm7125` family branch was absent. A different branch,
  `contrib/arielrossolato/sm7125` at
  `aede0295140f2ac24f2f3e8505f190142086089d`, exists; it is not silently
  treated as the required family branch.
- No `luma-kernel-7.2.15*` release tag was returned by `git ls-remote`.

Required maintainer action: choose and document the family-branch or contrib
adoption path, rebase/retarget and merge the kernel work with genuine authorship
and sign-offs, then publish a real release tag. Only afterward update
`device.toml`, the module recipe, BUILD.md, INSTALL.md, and the PR text atomically.
Do not repin to the moving head independently.

## Device-repository package names — source fixed, deployment external

The phase-1 audit now parses both main `Name:` headers and explicit
`%package -n` subpackages. Source specs cover every `[device_repo] replace +
install` name. `libfprint` and `fprintd` use their exact base names with
old-name migration aliases; `fprintd-pam` is a real split payload; and
`tqftpserv` was already an explicit subpackage of `luma-qcom-userspace` (the
earlier missing-name result was a first-`Name:`-only parser false positive).
Exact-name, payload, and build-script tests are in the reatoll test suite.
The daemon also has an optional exact-EVR `Recommends` for `fprintd-pam`;
weak dependencies may be disabled, so this is not a partial-install guarantee.
The PAM subpackage strongly requires the exact daemon EVR, and the supported
flow jointly replaces `libfprint`, `fprintd`, and `fprintd-pam`; do not override
the daemon alone.

The release concern was checked against the repository rather than assumed:
`scripts/os/release-at-merge.py` documents ADR-056, and
`scripts/os/lib/package_releases.py` plus `tests/os/test_release_at_merge.py`
substitute `@RELEASE@` and write the next release at merge. Local rpmbuilds
intentionally leave the token untouched; do not publish those local RPMs as
release artifacts.

Required maintainer action:

1. Review and merge the source naming changes; assign releases through the
   merge workflow rather than hand-bumping `Release:` fields.
2. For local staging only, follow `STAGING-DEPLOYMENT.md`: build every local
   RPM through the staging wrapper with one distinct id/manifest, prove source
   specs unchanged, and reject any installed NEVR equal to the candidate.
3. Publish the reviewed base-name RPMs in the signed external repository and
   reproduce a full signed-repository `build-device-kit.py` build.
4. Run an actual `rpm-ostree override replace`/install transaction on an
   explicitly authorized test deployment. Verify intended NEVR transitions and
   payload hashes before and after reboot. Source audits and local rpmbuilds
   do not prove the unseen external repository or phone transaction.

## Migration deployment gate — external

The package-owned migrations have isolated temporary-root tests, including
backup durability, inode revalidation, symlink/special-file refusal, and
payload-overlap canaries. No phone migration has run. A staging deployment
must verify both package-manager behavior and rpm-ostree `/etc` three-way
merge persistence after reboot: `%post` failure aborts an rpm-ostree
deployment, while plain dnf may leave the package installed with a scriptlet
error. It must also prove that scriptlet-time `/var` backups survive as the
persistent boot-time `/var` and remain readable; that is not guaranteed on
rpm-ostree clients. If legacy files re-materialize or backups do not survive,
move the cleanup to a packaged first-boot oneshot with a persistent backup
location; do not claim the current `%post` deletions or backup durability
persist until those tests pass. Capture the backup hash manifests in the
scriptlet environment and use the absence/payload checks in
`STAGING-DEPLOYMENT.md`; synthetic models are not a substitute for this gate.
The rmtfs staging check must also verify the usr-merge `/usr/sbin -> bin`
alias used by its validated ExecStart path.

## Safe generated-kit flashing — repo schema fixed, kit/hardware external

INSTALL.md and `device.toml` use `fastboot -S 8M flash` for userdata, kit, and
boot, followed by `fastboot reboot`; stock DTBO and all preserve partitions
remain untouched. The schema, `build-device-kit.py`, shared validator checks,
and generic/reatoll tests now accept only that exact optional prefix. The
validator and generator also require a single final `reboot` and the complete
`userdata` → `kit` → `boot` ordering (including rejecting a userdata/kit swap);
the exact reatoll sequence is pinned by a test. Negative tests reject other
sizes, positions, and orderings, and positive controls cover preserved-partition
checks in both the manifest and guide. Guide detection conservatively covers
intervening options, case and variable forms, shell continuations, slot/suffix
partitions, and broad `flashall`/`update` writes. It can flag a literal dangerous
example even in a prohibition, so guides must describe prohibitions without
copying such commands.

Required maintainer action: review/merge the schema change, produce a full
signed kit, inspect its generated FLASH.txt, and authorize any actual flash.
Do not bypass the validator or ship a generated FLASH.txt that omits or
alters the required option. The external kit owner must align its examples
separately.

## Identity, provenance, and QRTR

- Review `patches/rmtfs/reatoll/REVIEW.md`: identity functionality remains, but
  maintainer hand review, own-commit adoption, and SIM-present persistence
  testing are external.
- Review `research/PROVENANCE-BLOCKED.md`: legal/provenance acceptance or
  clean-room replacement is required before restoring withheld material.
- QRTR/H4 is not proven harmless. The kernel owner must reproduce and diagnose
  the flood/crash and land or document a client-lifecycle/transport fix.

## External kit, initramfs, and phone owners

- Align external FLASH.txt examples with their own stated `-S 8M` law and the
  validated userdata → kit → boot → reboot sequence. The external file also
  contains sensitive authentication text and private addresses; its owner must
  scrub that material and rotate any exposed credential. No secret is copied
  into this document.
- Remove every old wifi-mac writer/applier and align every boot-logger copy with
  the repo's proven single-quote/percent-escaped format, `UMask=0077`, and
  seven-day rotation before phone retesting.
- Perform the remaining hardware gates: fingerprint wrong-finger/lockout and
  legitimate unlock, Bluetooth controller/pairing, and SIM-present modem
  identity/persistence. Static tests are not substitutes. (Camera capture and
  orientation were live-verified 6/6 on 2026-12-26; see camera status update.)

## Verified remaining gaps (2026-12-25 compliance audit, updated 2026-12-25 wave-3 integration)

The following gaps were verified in the source tree on 2026-12-25. The
wave-3 integration worktree (`wt-integration`) combines all six wave-1
worktrees plus the wave-2 package-builders worktree; items marked **FIXED in
local integrated candidate** are resolved in the uncommitted integrated tree
but still require maintainer review, commit, and merge before they count as
fixed upstream. Items marked **STILL OPEN** remain unresolved and require
the named owner action.

| Gap | Status in local integrated candidate | Owner | Required action |
|-----|--------------------------------------|-------|-----------------|
| Merge commits + missing DCO `Signed-off-by` on `repos/luma` | **STILL OPEN** | Repo maintainer | Rebase/merge with genuine authorship and DCO sign-offs before publication |
| 4,516-line per-device kernel parity fragment vs `docs/kernel.md` family fragment rule | **STILL OPEN** | Kernel owner | Split/reduce `sm7125-reatoll-parity.fragment` into the family fragment structure |
| Duplicate CODEOWNERS entries | **FIXED in local integrated candidate** (wt-quick-fixes: duplicates consolidated to single lines with both owners) | Repo maintainer | Review and merge the deduplicated `.github/CODEOWNERS` |
| `localtime` symlink in platform package | **FIXED in local integrated candidate** (wt-quick-fixes: changed from `Europe/Rome` to `UTC`) | Platform owner | Review and merge the UTC symlink change |
| Missing SPDX headers on some source files | **FIXED in local integrated candidate** (wt-spdx: `SPDX-License-Identifier` added to 58 files) | Repo maintainer | Review and merge the SPDX header additions |
| Beta 2 camera still-capture crash (2026-12-25) | **RESOLVED 2026-12-26** — 6/6 cameras stream, snap/save, and are correctly oriented; viewfinders are portrait `720x1280` and saved stills are upright | Camera owner | None — closed by R3 tag-strip fix and R4 `.05` live verification; keep regression coverage |
| `luma-vitals-power-guard` systemd ordering cycle | **FIXED in local integrated candidate** (wt-systemd-waydroid: `WantedBy` changed from `multi-user.target` to `graphical.target` to break the cycle with power-profiles-daemon) | Platform owner | Review and merge the unit ordering fix |
| `hexagonrpcd.conf` sysusers parse error + missing `qcom-efsd`/`make-dynpart-mappings`/`hexagonrpcd` builders | **FIXED in local integrated candidate** (wt-pkg-builders: sysusers fragment corrected to `u fastrpc -`; 3 new builder scripts added at `scripts/packages/build-{qcom-efsd,make-dynpart-mappings,hexagonrpcd}.sh`; `hexagonrpcd.spec` `%{_unitdir}/udev/rules.d` → `%{_udevrulesdir}` path fix) | Platform owner | Review and merge the builder scripts and spec fixes |
| `build-prairie-waydroid-windowing.sh` not wired into build flow | **FIXED in local integrated candidate** (wt-systemd-waydroid: reatoll device patches wired into the script via `LUMA_WAYDROID_DEVICE=reatoll`) | Waydroid owner | Review and merge the wiring change |
| `10-fastrpc.rules` RPM file conflict between `hexagonrpcd` and `luma-reatoll-platform` | **FIXED in local integrated candidate** (W3-1: `hexagonrpcd` retains ownership with MIT provenance; duplicate source file, spec `%files` entry, and spec `%check` references removed from `luma-reatoll-platform`; udev rule content identical in both) | Platform owner | Review and merge the conflict resolution |
| Missing reatoll entries in `package-license-expressions.json` and `third-party-source-register.json` | **FIXED in local integrated candidate** (W3-1: 11 package license entries + `LicenseRef-Fedora-Firmware` identifier added; 8 source register components + BUILD.md source document added) | Repo maintainer | Review and merge the register entries |
| `build-luma-reatoll-firmware.sh` missing | **FIXED in local integrated candidate** (wt-firmware-script: new executable script added at `scripts/packages/build-luma-reatoll-firmware.sh`) | Platform owner | Review and merge the new firmware builder script |
| `FULL_KERNEL_RECOMPILE=false` | **STILL OPEN** | Kernel owner | Enable full kernel recompile and verify deployed-config equivalence |
| C4 history rewrite | **STILL OPEN** — not authorized or executed | Repo maintainer | Separate explicit authorization required; see addendum below |
| ADR-005 provenance (withheld material) | **STILL OPEN** | Legal/provenance owner | Legal/provenance acceptance or clean-room replacement required before restoring withheld material |
| Hardware gate (fingerprint, Bluetooth, SIM/modem) | **STILL OPEN** | Hardware/test owner | Perform remaining authorized on-device hardware tests; camera capture/orientation is closed (2026-12-26); static tests are not substitutes |

## C4 history-rewrite addendum — not authorized or executed

The external `history-rewrite-plan.md` already has local-ref inventory
(§5.1), private-text/commit-message remediation (§7.4), and verification (§7.5).
Retain those gates, including owner review of `privacy-rewrite-work`,
`privacy-rewrite-noarchives-work`, `agent/reatoll-beta2-work`, `refs/original/*`,
and `refs/privacy-audit/*`. Add the following round-2 steps to any future
authorized runbook:

1. **Preserve the staged state as sensitive material.** In an access-controlled
   backup, record `git status`, `git diff --cached --binary`, untracked files,
   and the private preservation manifest. Deletion diffs can themselves display
   removed identifiers, decompiled code, or donor payloads.
2. **Rewrite only in the approved fresh clone.** Inventory every local/remote
   ref and keep work/backup/audit refs out of publication. Do not delete refs,
   expire reflogs, or prune objects without the explicit owner gate.
3. **Reapply the staged change set onto the rewritten tip in a separate
   worktree.** Resolve moved/deleted paths deliberately. Do not reintroduce
   quarantined source, raw donor payloads, deleted heal/wifi-mac/cal-stage units,
   old identifiers, or private commit-message text.
4. **Verify the reapplied result, not just the rewritten history.** Run the full
   validator, all reatoll tests, privacy positive controls including `packaging/`,
   available spec checks, and `git diff --cached --check`. Inspect the staged
   diff itself for private removed lines and run the scanner over every ref.
5. **Scrub collaboration text and credentials.** Update the external PR draft
   and actual PR body, external kit instructions, and any new commit messages;
   rotate exposed credentials rather than merely deleting them from one file.

No C4 rewrite, ref update, reflog expiry, garbage collection, or force-push was
performed in round 2.

## Camera status update — 2026-12-26 (CLOSED: 6/6 working and correctly oriented)

- **Status:** all **6/6 cameras are working and correctly oriented** on the live
  phone, verified inside the real `org.projectluma.Camera` Flatpak sandbox
  through the production camera-portal path on the K2 kernel
  (`7.2.15-luma1-reatoll+ #orch-20261226-k2`) with the `.05` stack live
  (`libfprint` reatoll9, `fprintd`/`fprintd-pam` reatoll1.7,
  `luma-reatoll-platform` 0.7.1-14); `systemctl is-system-running=running`,
  0 failed units.
- **Viewfinders:** all 6/6 portrait `720x1280`. `strip_image_orientation_tag()`
  in `camera_backend.py` (wired into `camera.py`, `camera_video.py`,
  `notes_capture.py`) removes the `pipewiresrc` `image-orientation` tag so
  `gtk4paintablesink` no longer applies a second rotation on top of the app's
  `videoflip`.
- **Saved stills:** upright on all 6 sensors; `jpegenc`/`appsink` ignore the
  orientation tag, so the tag-strip fix corrects the viewfinder without
  changing upright still output. This closes the 2026-12-25 still-capture
  blocker and saved-picture orientation open item.
- **Authoritative DT rotations (6/6):** `s5kgw1=270`, `s5k3m5=90`, `hi846=270`,
  `gc2375h=90`, `imx471=270`, `gc8054=90`.
- **Evidence:** `build/orch-20261226/r3/reports/r3-cam-capture-audit.md`,
  `r3-fix-camera-tagstrip.md`, `r3-final-deploy-verify.md`, and
  `build/orch-20261226/r4/reports/r4-final-deploy-verify.md`. Fix commits:
  `6db1a57d3` (nightly) / `9b2a391f4` (integration); R4 verification code
  commits `d627a702c` / `636aeed13`.
