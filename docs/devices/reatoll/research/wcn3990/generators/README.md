<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# WCN3990 Firmware — Structural Generators

Reviewable source generators for WCN3990 WiFi/Bluetooth data structures.
Provenance and format notes do not relicense original firmware, donor captures,
or local device inputs. Direct decompilation-derived material and raw donor
payloads are covered by [the provenance blocker](../../PROVENANCE-BLOCKED.md).

## Generated Files

| File | Size | Generator | Reproducibility |
|------|------|-----------|-----------------|
| `firmware-5.bin` | 60 B | `gen_firmware_5.py` | Compare with the same local reference blob |
| `crnv21.bin` | 4,587 B | `gen_crnv21.py` | Zeroed structural placeholder by default; byte identity requires complete local JSON and a local reference |
| `board-2.bin` | 893,528 B | `gen_board2.py` | Requires local extracted JSON and a local reference blob |

## Privacy and Provenance

- `crnv21_data.py` tracks only observed tag IDs and payload lengths. Every
  payload, including tag 2, tag 22 RF calibration, tag 41, and section 2, is a
  zeroed placeholder. No donor payload or per-device calibration is tracked.
- Default `crnv21.bin` output is a structural reference and is **not
  deployable**. Structure observations are partial and are not a complete or
  independently verified firmware reconstruction.
- Capture-specific generation requires a complete local JSON input. The legacy
  tag-2-only `WCN3990_BD_ADDR` override is retained for parser testing but is
  not sufficient for a capture-specific byte-identity claim.
- Put reference blobs and local JSON in `./blobs/`, which is ignored by git, or
  another untracked local path. Never commit firmware captures, calibration,
  device identifiers, or local input files.
- Byte-identical claims apply only to an explicit comparison against the same
  local reference with all required local inputs. Universal reproducibility,
  hardware deployability, and redistribution rights are not claimed.

## Local CRNV21 JSON

`WCN3990_CRNV21_JSON` (or `CRNV21_JSON` for `make verify`) names a local JSON
file with exactly this shape:

```json
{
  "nvm_tags": {
    "2": "<hex payload for tag 2>",
    "17": "<hex payload for tag 17>"
  },
  "section2": "<hex payload for section 2>"
}
```

The example is abbreviated: a valid file must contain **all 44 tag IDs** with
exactly the template length for each tag, plus exactly 1,000 bytes for section
2. Tag 2 cannot use the all-zero placeholder. Missing, extra, malformed, or
wrong-length inputs fail nonzero. Payload values are not logged.

## Limitations

- Tag IDs and payload lengths are partial observations, not a complete
  independent firmware specification. Default output is non-deployable.
- Complete local inputs and references are required for capture-specific byte
  identity. Missing references are skipped and are never reported as matches.
- No hardware behavior, universal reproducibility, or redistribution right is
  claimed. Raw donor material remains under the provenance blocker.

## Build and Verify

```bash
make all                         # firmware-5.bin + zeroed structural crnv21.bin
make board-2 BOARD2_JSON=/local/path/board-2-extracted.json
make verify                      # compare available ignored local references
make verify CRNV21_JSON=/local/path/crnv21.json
make extract-board2              # local ignored reference -> local JSON
make clean
```

`make verify` skips unavailable comparisons but exits nonzero on **any**
attempted comparison mismatch. A skip is not a reproducibility proof. The
CRNV21 comparison generates a separate `build/crnv21-local.bin`; `make all`
always generates the zeroed placeholder regardless of address environment
variables.

## Structure

```
generators/
├── Makefile
├── crnv21_data.py       # tag IDs/lengths; all payloads zeroed
├── extract_board2.py    # local reference -> local JSON
├── gen_board2.py        # local JSON -> board-2.bin
├── gen_crnv21.py        # structure + validated complete local input
├── gen_firmware_5.py    # ath10k metadata stub
└── blobs/               # ignored local inputs/references; not committed
```
