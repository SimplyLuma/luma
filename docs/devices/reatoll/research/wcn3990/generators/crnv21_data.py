# SPDX-License-Identifier: Apache-2.0
"""
CRNV21 structural template — WCN3990 Bluetooth NVRAM configuration.

Provenance: tag IDs and payload lengths were observed during firmware
analysis. Every payload below is a zeroed placeholder; no raw donor bytes,
BD_ADDR, RF calibration, or other per-device data are tracked. Default
output is NOT deployable. Apache-2.0 applies only to this original template
arrangement, not to donor firmware or any local capture-specific input.
Use gen_crnv21.py with a complete untracked local JSON input for an
explicit local comparison; see README.md and PROVENANCE-BLOCKED.md.
"""

# Known tag names; unknown tags retain their numeric identifiers.
TAG_NAMES = {2: 'BD_ADDR', 17: 'HCI', 27: 'DEEP_SLEEP'}

# NVM tags: (tag_id, zeroed_payload). Lengths preserve the observed structure.
NVM_TAGS = [
    (  2, bytes(6)),  # BD_ADDR: zeroed placeholder
    ( 17, bytes(9)),  # HCI: zeroed placeholder
    ( 22, bytes(57)),  # TAG_22: zeroed placeholder
    ( 27, bytes(1)),  # DEEP_SLEEP: zeroed placeholder
    ( 32, bytes(2)),  # TAG_32: zeroed placeholder
    ( 35, bytes(68)),  # TAG_35: zeroed placeholder
    ( 36, bytes(16)),  # TAG_36: zeroed placeholder
    ( 37, bytes(32)),  # TAG_37: zeroed placeholder
    ( 38, bytes(53)),  # TAG_38: zeroed placeholder
    ( 41, bytes(236)),  # TAG_41: zeroed placeholder
    ( 42, bytes(60)),  # TAG_42: zeroed placeholder
    ( 43, bytes(28)),  # TAG_43: zeroed placeholder
    ( 44, bytes(50)),  # TAG_44: zeroed placeholder
    ( 45, bytes(44)),  # TAG_45: zeroed placeholder
    ( 50, bytes(222)),  # TAG_50: zeroed placeholder
    ( 51, bytes(60)),  # TAG_51: zeroed placeholder
    ( 57, bytes(44)),  # TAG_57: zeroed placeholder
    ( 60, bytes(132)),  # TAG_60: zeroed placeholder
    ( 62, bytes(28)),  # TAG_62: zeroed placeholder
    ( 64, bytes(92)),  # TAG_64: zeroed placeholder
    ( 65, bytes(28)),  # TAG_65: zeroed placeholder
    ( 67, bytes(12)),  # TAG_67: zeroed placeholder
    ( 71, bytes(20)),  # TAG_71: zeroed placeholder
    ( 78, bytes(2)),  # TAG_78: zeroed placeholder
    ( 79, bytes(92)),  # TAG_79: zeroed placeholder
    ( 80, bytes(16)),  # TAG_80: zeroed placeholder
    ( 83, bytes(8)),  # TAG_83: zeroed placeholder
    ( 84, bytes(100)),  # TAG_84: zeroed placeholder
    ( 85, bytes(124)),  # TAG_85: zeroed placeholder
    ( 86, bytes(16)),  # TAG_86: zeroed placeholder
    ( 87, bytes(16)),  # TAG_87: zeroed placeholder
    ( 88, bytes(144)),  # TAG_88: zeroed placeholder
    ( 89, bytes(196)),  # TAG_89: zeroed placeholder
    ( 90, bytes(8)),  # TAG_90: zeroed placeholder
    ( 91, bytes(188)),  # TAG_91: zeroed placeholder
    ( 92, bytes(64)),  # TAG_92: zeroed placeholder
    ( 95, bytes(103)),  # TAG_95: zeroed placeholder
    (111, bytes(204)),  # TAG_111: zeroed placeholder
    (112, bytes(232)),  # TAG_112: zeroed placeholder
    (114, bytes(132)),  # TAG_114: zeroed placeholder
    (150, bytes(30)),  # TAG_150: zeroed placeholder
    (151, bytes(4)),  # TAG_151: zeroed placeholder
    (153, bytes(52)),  # TAG_153: zeroed placeholder
    (155, bytes(16)),  # TAG_155: zeroed placeholder
]

# Vendor-specific section: zeroed structural placeholder, not donor data.
SECTION2_DATA = bytes(1000)
