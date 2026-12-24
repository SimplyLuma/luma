# WCN3990 Firmware — From-Source Generators

This directory contains reviewable source code generators for WCN3990
WiFi/Bluetooth firmware data files. All generators produce byte-identical
output to the original proprietary blobs.

## Generated Files

| File | Size | Generator | Status |
|------|------|-----------|--------|
| `firmware-5.bin` | 60 B | `gen_firmware_5.py` | ✅ Byte-identical |
| `crnv21.bin` | 4,587 B | `gen_crnv21.py` | ✅ Byte-identical |
| `board-2.bin` | 893,528 B | `gen_board2.py` | ✅ Byte-identical |

## Not Yet From-Source

| File | Size | Reason |
|------|------|--------|
| `wlanmdsp.mbn` | 3.7 MB | Full QuRT RTOS WLAN stack (Hexagon), person-years effort |
| `crbtfw21.tlv` | 177 KB | ARM Thumb-2 BT patch, partial HCI-only possible (2-4 person-months) |

## Build

```bash
make all          # Generate all files
make verify       # Verify byte-identical to originals
make clean        # Remove build artifacts
```

## Structure

```
src/
├── generators/
│   ├── gen_firmware_5.py    # ath10k metadata stub (60 bytes)
│   ├── gen_crnv21.py        # BT NVRAM config (44 tags + vendor section)
│   ├── gen_board2.py        # WLAN board data (RF calibration)
│   └── extract_board2.py    # Extract board-2.bin to JSON
├── data/
│   ├── crnv21_data.py       # NVM tag data (44 tags as Python bytes)
│   └── board-2-extracted.json  # Board data (base64-encoded sections)
└── Makefile
```

## Format Documentation

See `../reports/WCN3990_FIRMWARE_ANALYSIS_REPORT.md` for complete
format documentation of all WCN3990 firmware files.
