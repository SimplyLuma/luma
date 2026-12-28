<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Package naming convention for the reatoll device repository

## The rule

Packages in the reatoll device repository that **replace a base OS
package** must use the **base package name** as their RPM `%{NAME}`, with
`Provides` and `Obsoletes` headers for the old device-suffixed name. Packages
that are **new** (no base OS equivalent) use a descriptive name, optionally
with a device suffix.

## Why base names for replacements

The `device.toml` `[device_repo] replace` directive and
`scripts/devices/build-device-kit.py` match **exact RPM `%{NAME}` values**.
A package named `fprintd-reatoll` cannot satisfy `replace = ["fprintd"]`
because the names do not match. `Provides: fprintd` alone is also
insufficient — the replace mechanism looks at the package name, not its
provides.

The implemented pattern for a replacement package is:

```spec
Name:           fprintd
Version:        1.94.4
Release:        1.luma.reatoll1.2%{?dist}
Provides:       fprintd-reatoll = %{version}-%{release}
Obsoletes:      fprintd-reatoll <= %{version}-%{release}
```

This way:
- `replace = ["fprintd"]` in device.toml matches the exact name `fprintd`;
- `Obsoletes: fprintd-reatoll` cleanly upgrades any previously installed
  `fprintd-reatoll` package;
- `Provides: fprintd-reatoll` keeps dependency resolution working for
  anything that required the old name.

The `Release:` field is not hand-bumped in the source change. The merge
workflow assigns the release under `CONTRIBUTING.md`; unreleased changelog
entries use `@RELEASE@`. The implementation is `scripts/os/release-at-merge.py`
(ADR-056), with substitution in `scripts/os/lib/package_releases.py` and
coverage in `tests/os/test_release_at_merge.py`. Local verification builds do
not substitute the token and must not be published as release RPMs.

## Current source state

| Spec file | Actual RPM name(s) | Source status |
|-----------|--------------------|---------------|
| `fprintd-reatoll.spec` | `fprintd`, plus real `fprintd-pam` subpackage | Base names implemented; old `fprintd-reatoll` provided/obsoleted; PAM payload split and checked |
| `libfprint-reatoll.spec` | `libfprint` | Base name implemented; old `libfprint-reatoll` provided/obsoleted |
| `luma-qcom-userspace.spec` | includes `%package -n tqftpserv` | Exact `tqftpserv` name already present; an earlier first-`Name:`-only audit was a false positive |
| `rmtfs-reatoll.spec` | `rmtfs-reatoll` | New device package, not in `replace`; suffix is appropriate |
| `kernel-modules-luma-reatoll.spec` | `kernel-modules-luma-reatoll` | New package, no base equivalent |
| `luma-reatoll-firmware.spec` | `luma-reatoll-firmware` | New package |
| `luma-reatoll-platform.spec` | `luma-reatoll-platform` | New package |
| `diag.spec` | `diag` | Matches manifest |
| `qcom-efsd.spec` | `qcom-efsd` | Matches manifest |
| `hexagonrpcd.spec` | `hexagonrpcd` | Matches manifest |
| `libssc.spec` | `libssc` | Matches manifest |
| `make-dynpart-mappings.spec` | `make-dynpart-mappings` | Matches manifest |

The recipe filenames deliberately retain their device suffixes where they
organize device-specific source, patches, manifests, and build scripts. The
spec **file name** is independent of the RPM `%{NAME}`; only the header and
`%package -n` declarations determine exact package identity.

## device.toml replace list

```toml
[device_repo]
replace = ["libfprint", "fprintd", "fprintd-pam"]
```

Each name in `replace` must exactly match an RPM `%{NAME}` or explicit
`%package -n` subpackage in the device repository. The reatoll tests parse
both forms and compare the complete `replace + install` set against all
source specs. `fprintd-pam` is a real subpackage containing
`pam_fprintd.so`, not a stub and not a module hidden in the daemon RPM.

## Exact-name audit and remaining external gate (2026-12-24)

The phase-1 subpackage-aware source audit covers every `[device_repo]
replace + install` name, and `kit_document()` accepts that source package
set in the unit tests. Build scripts also look for the actual base-name RPM
filenames and verify migration headers and separate daemon/PAM payloads.

This does **not** prove the contents of the unseen signed external
repository or an actual `rpm-ostree override replace` transaction. The
maintainer must still publish the reviewed base-name RPMs, reproduce a full
signed-repository `build-device-kit.py` build, and test replacement/install
on an explicitly authorized deployment before generating or deploying a
kit. See [MAINTAINER-ACTIONS.md](MAINTAINER-ACTIONS.md) and the phase-1
report for actual build evidence.

## Migration path

The source-side migration is implemented as follows:

1. Change the actual RPM `Name:` to the base name; retain the recipe filename
   when it usefully identifies the device source recipe.
2. Add versioned `Provides` and `Obsoletes <= %{version}-%{release}` for
   the old device-suffixed name, including an equal-EVR previous package
   without choosing a new source release.
3. Split `pam_fprintd.so` into the exact `fprintd-pam` subpackage and test that
   it is absent from the daemon payload. PAM strongly requires the exact daemon
   EVR; the daemon's matching recommendation is optional and weak. The supported
   device-repository flow jointly replaces `libfprint`, `fprintd`, and
   `fprintd-pam`, rather than relying on a daemon-only override.
4. Leave every existing `Release:` field unchanged; the merge workflow
   assigns the release.
5. Rebuild and inspect RPM names, headers, and payloads; run the exact-name
   and mismatch tests.
6. Externally publish a signed repository and prove both
   `build-device-kit.py` and actual `rpm-ostree override replace` behavior.

## Bluetooth runtime address

`luma-bt-addr.sh` ships no fixed or donor Bluetooth address. It reads
`/var/lib/luma-bt-addr/address` when present; otherwise it generates a locally
administered unicast address from `/dev/urandom`, stores it mode `0600`, and
reuses it for stable pairing across reboots. An administrator can pre-provision
that file with another locally administered unicast address. Invalid values and
`btmgmt` failures exit nonzero and are never logged with the address.

Deployment still requires a controller/pairing check after reboot; mocked
tests prove script behavior, not WCN3990 hardware behavior.
