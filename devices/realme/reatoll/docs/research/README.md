# reatoll firmware research

Clean-room reverse-engineering documentation for the Realme 6 Pro
(SM7125, reatoll) firmware components. All source code here is
reviewable — either original open-source or clean-room reconstruction
from binary analysis.

## Contents

| Directory | Component | What it documents |
|-----------|-----------|-------------------|
| `novatek/` | NT36672C touchscreen | Joint hill-climbing solver (r13-r15), 8,946 PC coverage (35.4%), branch/ALU semantic tables, 251+ tests |
| `goodix-ta/` | Goodix fingerprint TrustZone TA | Command dispatcher (106-entry jump table), template format (TLV+CRC-32), HMAC key hierarchy, QSEE interface |
| `adsp-cdsp/` | Audio/Compute DSP | Firmware extraction, PAS ID map (ADSP=1, CDSP=18), QMI service registry, APR subsystem inventory, clean-room headers |
| `wcn3990/` | WiFi/BT combo chip | WLAN DSP architecture (4,300 lines, 230 symbols), BT patch HCI reconstruction, byte-identical data file generators |
| `modem/` | Cellular baseband | Memory map (31 phdrs), QMI/DIAG protocol handlers, NV item structure, clean-room C reconstructions |
| `fingerprint/` | Goodix fingerprint stack | Kernel driver (576 lines), userspace daemon (4,300 lines), libfprint driver (879 lines), Milan protocol spec |
| `camera/` | Camera userspace | libcamera qcom-camss pipeline patch, software ISP design, blob audit (camera path 100% reviewable) |

## PAS-Locked Components

Several components are PAS-locked (Peripheral Authentication Service).
TrustZone verifies Qualcomm signatures against fused eFuses — custom
builds cannot be loaded on production devices. For these, this directory
contains reviewable source documentation of what the firmware does,
not loadable replacements. Original signed binaries are used for device
operation. See `BLOB_AUDIT.md` for the full breakdown.

## Labeling

All reconstructions are labeled as clean-room derivations from binary
analysis. They are not original proprietary source code.
