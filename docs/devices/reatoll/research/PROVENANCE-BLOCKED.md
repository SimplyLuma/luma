<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Provenance and redistribution blocker

**Status: NEEDS MAINTAINER DECISION and legal/provenance review. No
redistribution permission is asserted for the withheld material.**

Round 2 removed the following material from the current public tree:

- `modem/src/`: three C files whose own headers identify Ghidra
  decompilation as their source.
- `goodix-ta/src/`: reconstruction C headers/sources and their documentation
  Makefile whose own headers identify disassembly/decompilation derivation.
- The raw donor payloads formerly embedded in
  `wcn3990/generators/crnv21_data.py`, including per-device calibration data.
  The tracked replacement contains structural tag IDs/lengths and zeroed
  placeholders only; capture-specific inputs must remain local and untracked.

These labels and the previous Apache-2.0 stamps did not establish the right
to relicense or redistribute derived material. No new `LicenseRef` or license
grant has been invented. The editor preserved the removed material outside
the repository with restrictive permissions and a private SHA-256 manifest;
its local location is recorded only in the private edit summary.

## Required maintainer actions

1. Complete the ADR-005 provenance/legal review and determine the controlling
   rights, notices, source obligations, and redistribution scope for each item.
2. Replace withheld code with independently authored clean-room implementations
   or obtain an explicit applicable license. Renaming decompilation-derived
   code as “clean-room” is not sufficient.
3. Keep donor firmware, raw captures, calibration, addresses, and other local
   device inputs outside version control unless separately authorized.
4. If publication is approved, restore the exact notices and license texts in a
   reviewed change; do not apply Luma's original-material defaults by fiat.
5. Handle historical copies through the separately authorized C4 process.
   This current-tree removal does not rewrite Git history or refs.

The remaining documents are binary-analysis notes, not a license grant, a
complete reconstruction, or evidence that the withheld code is buildable or
deployable.
