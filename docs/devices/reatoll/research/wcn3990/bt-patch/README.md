<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# WCN3990 Bluetooth Patch — Clean-Room Source Reconstruction

## Overview

This directory contains **clean-room reconstructions** of the WCN3990 Bluetooth
patch firmware (`crbtfw21.tlv`). All code is derived from binary analysis of the
original firmware blob combined with public Bluetooth specifications. No
proprietary Qualcomm source code was used.

**PAS-LOCKED WARNING**: The WCN3990 is PAS (Protected Access Signature) locked.
Custom firmware built from this source **CANNOT** be loaded on production
devices. This code exists for **review, documentation, and educational purposes
only**.

## Files

| File | Description |
|------|-------------|
| `hci_commands.c` | HCI command handlers (Reset, Read Local Version, Read BD_ADDR, LE commands, etc.) |
| `hci_transport.c` | H4 UART transport layer (packet framing, RX state machine, TX path) |
| `tlv_packer.py` | Python tool to package compiled code into QCA TLV format |
| `README.md` | This file |

## What Was Reconstructed

### From Binary Analysis of crbtfw21.tlv

- **TLV format**: PATCH header structure, entry point (0x209e4), product ID (0x000a), ROM build (0x0201)
- **Build information**: `BTFM.CHE.2.1.3.c7-00024-QCACHROM-1`, built `Dec 4 2018 01:29:49`
- **Architecture**: ARM Thumb-2 (Cortex-M) rampatch — patches ROM code on the controller
- **Entry point code**: Initialization sequence at 0x209e4 (clock setup, memory init, subsystem init)
- **Rampatch redirection table**: ~0x238a4 — maps ROM function addresses to patch replacements
- **Patch data table**: ~0x2af40 — data patch entries with target addresses and lengths
- **HCI command set**: Standard Bluetooth HCI commands + Qualcomm vendor-specific commands
- **Controller state**: BD_ADDR, buffer sizes, feature bitmasks, default parameters

### From Public Specifications

- **HCI command opcodes**: Bluetooth Core Spec Vol 2, Part E
- **HCI event codes**: Bluetooth Core Spec Vol 2, Part E
- **H4 transport protocol**: Bluetooth Core Spec Vol 4, Part A
- **Error codes**: Bluetooth Core Spec Vol 2, Part D
- **TLV format**: Linux kernel `drivers/bluetooth/btqca.h` (GPL)

## What Was NOT Reconstructed

The following components are too complex or proprietary to reconstruct
and remain as binary-only:

- **Link Manager Protocol (LMP)** stack — full BR/EDR connection management
- **BLE Link Layer (LL)** — BLE connection state machine, encryption
- **RF calibration algorithms** — require lab equipment and Qualcomm docs
- **BT/WiFi coexistence** arbitration logic
- **Audio subsystems** (SCO/eSCO, PCM/I2S interfaces)
- **Deep sleep power management** state machines
- **Qualcomm diagnostic (DIAG) logging**
- **The ROM code itself** — this is a patch, not a standalone firmware

## Building

### Prerequisites

```bash
# ARM Cortex-M toolchain (any of these work)
arm-none-eabi-gcc    # GCC ARM embedded
# or
clang --target=arm-none-eabi
```

### Compile HCI Stub

```bash
# Compile for Cortex-M4 (Thumb-2)
arm-none-eabi-gcc -c -mthumb -mcpu=cortex-m4 -O2 \
    -o hci_commands.o hci_commands.c
arm-none-eabi-gcc -c -mthumb -mcpu=cortex-m4 -O2 \
    -o hci_transport.o hci_transport.c

# Link (requires linker script for WCN3990 memory layout)
arm-none-eabi-ld -T wcn3990.ld -o wcn3990_stub.elf \
    hci_commands.o hci_transport.o

# Extract raw binary
arm-none-eabi-objcopy -O binary wcn3990_stub.elf wcn3990_stub.bin
```

### Package into TLV Format

```bash
# Package as PATCH TLV
python3 tlv_packer.py patch \
    --input wcn3990_stub.bin \
    --output crbtfw21_custom.tlv \
    --entry 0x209e4 \
    --product-id 0x000a \
    --rom-build 0x0201

# Verify the TLV
python3 tlv_packer.py verify --input crbtfw21_custom.tlv
```

## Minimal HCI Stub

The reconstructed `hci_commands.c` implements a minimal HCI stub that responds
to the following commands:

| Command | Opcode | Description |
|---------|--------|-------------|
| HCI_Reset | 0x0c03 | Reset controller to defaults |
| HCI_Read_Local_Version_Info | 0x1001 | Return HCI/LMP version, manufacturer |
| HCI_Read_Local_Supported_Commands | 0x1002 | Return 64-byte command bitmask |
| HCI_Read_Local_Supported_Features | 0x1003 | Return 8-byte LMP features |
| HCI_Read_Buffer_Size | 0x1005 | Return ACL/SCO buffer sizes |
| HCI_Read_BD_ADDR | 0x1009 | Return Bluetooth device address |

This is sufficient for the host Bluetooth stack to enumerate the controller
and read its basic capabilities. It does NOT implement actual Bluetooth
connections, audio, or LE functionality.

## WCN3990 Controller Defaults (from Binary Analysis)

| Parameter | Value | Source |
|-----------|-------|--------|
| BD_ADDR | XX:XX:XX:XX:XX:XX | NVM tag 2 (crnv21.bin) |
| HCI Version | 0x08 (BT 4.2) | Binary analysis |
| Manufacturer | 0x001d (Qualcomm) | Bluetooth SIG assigned |
| ROM Build | 0x0201 | Patch header |
| Patch Version | 0x0002 | Patch header |
| ACL MTU | 1024 bytes | Binary analysis |
| SCO MTU | 255 bytes | Binary analysis |
| LE MTU | 251 bytes | Binary analysis (DLE supported) |
| LE White List Size | 8 entries | Binary analysis |
| LE Resolving List Size | 8 entries | Binary analysis |
| Build String | BTFM.CHE.2.1.3.c7-00024-QCACHROM-1 | String at 0x2aef4 |
| Build Date | Dec 4 2018 01:29:49 | String at 0x2aed4 |

## TLV Format Reference

### PATCH TLV (crbtfw21.tlv)

```
Offset  Size  Description
0x00    4     TLV header: type=1 (PATCH), length=0x02b3a0
0x04    24    Patch header:
              +0x00  uint32  total_size     = 0x0002b2a0
              +0x04  uint32  data_length    = 0x0002b288
              +0x08  uint8   format_version = 0x01
              +0x09  uint8   signature      = 0x02
              +0x0a  uint8   download_mode  = 0x03 (QCA_SKIP_EVT_VSE_CC)
              +0x0b  uint8   reserved1      = 0x00
              +0x0c  uint16  product_id     = 0x000a
              +0x0e  uint16  rom_build      = 0x0201
              +0x10  uint16  patch_version  = 0x0002
              +0x12  uint16  reserved2      = 0x8000
              +0x14  uint32  entry          = 0x000209e4
0x1c    N     ARM Thumb-2 patch data (176,776 bytes)
```

### NVM TLV (crnv21.bin)

```
Offset  Size  Description
0x00    4     TLV header: type=4 (ENCLOSING), length=total
0x04    4     TLV header: type=2 (NVM), length=nvm_data
0x08    N     NVM tags, each:
              +0x00  uint16  tag_id
              +0x02  uint16  tag_len
              +0x04  uint32  reserve1
              +0x08  uint32  reserve2
              +0x0c  N       tag data
```

## Testing the TLV Packer

```bash
# Create a minimal test binary (256 bytes of Thumb-2 NOPs)
python3 -c "
import struct
# Thumb NOP = 0xbf00 (LE: 00 bf)
nop = b'\x00\xbf'
data = nop * 128  # 256 bytes
with open('/tmp/test_code.bin', 'wb') as f:
    f.write(data)
"

# Package it
python3 tlv_packer.py patch -i /tmp/test_code.bin -o /tmp/test.tlv

# Verify
python3 tlv_packer.py verify -i /tmp/test.tlv

# Compare with original header structure
python3 tlv_packer.py verify -i <workspace>/wcn3990-firmware-work/blobs/crbtfw21.tlv
```

## License

This clean-room reconstruction is provided for research and educational
purposes as part of the Luma phone project. The original firmware blobs
are proprietary to Qualcomm Technologies, Inc.

The TLV format definitions are derived from the Linux kernel (GPL-2.0)
`drivers/bluetooth/btqca.h`.
