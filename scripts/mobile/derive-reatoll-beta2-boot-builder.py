#!/usr/bin/env python3
"""Derive scripts/mobile/build-reatoll-beta2-boot-image.sh from the official
Beta 1 builder, using asserted exact replacements and hardcoded Beta 2 pins.

Why a generated variant instead of editing the official builder:
- the official builder's pins are fixed and enforced by
  test_official_builder_enforces_beta_and_debug_pins; environment-overridable
  pins would weaken that reviewed property;
- the Beta 2 image must re-base onto the proven on-phone v24 kernel, DTB and
  header readback, because the pinned Beta 1 DTB is the Dec-21 boot-failure
  DTB and the Beta 1 kernel does not match the kernel-modules 1.22 RPM;
- the pinned donor boot image is not present on the build host, but its raw
  ramdisk cpio is (sha256 70024c36..., the cleaner's expected input), so the
  variant takes the ramdisk from --donor-cpio and only the header fields from
  --header-image.

Usage: derive-reatoll-beta2-boot-builder.py [--check]
--check verifies the committed variant is up to date instead of writing it.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "scripts/mobile/build-reatoll-boot-image.sh"
TARGET = ROOT / "scripts/mobile/build-reatoll-beta2-boot-image.sh"

KERNEL_V24 = "514b8bab45e26f01fa186374e2e59c967d3bc9e5c65eea2071d1516d125bafd8"
DTB_V24 = "9ef2fa1959083325839836f1016889a8adac09220fa25c25156106d190dbfbd9"
HEADER_V24 = "6406bb15a29ca28e2330d0d1316d1806b4088f780521af4d3aec12831419b7de"

NOTICE = """# GENERATED FILE, do not edit by hand. Derived from
# scripts/mobile/build-reatoll-boot-image.sh by
# scripts/mobile/derive-reatoll-beta2-boot-builder.py; edit that generator and
# regenerate. Beta 2 re-base onto the proven on-phone v24 kernel, DTB and
# header readback. The official Beta 1 builder and its pins are unchanged.
"""

REPLACEMENTS = [
    (
        "#!/usr/bin/env bash\n# SPDX-License-Identifier: Apache-2.0",
        "#!/usr/bin/env bash\n" + NOTICE + "# SPDX-License-Identifier: Apache-2.0",
    ),
    (
        "# R13+R7 Beta 1.0 Image.gz, DTB and g_serial.ko.zst inputs.",
        "# R13+R7 Beta 1.0 Image.gz, DTB and g_serial.ko.zst inputs. This generated\n"
        "# Beta 2 variant instead pins the proven on-phone v24 kernel and DTB\n"
        "# recorded below and requires --donor-cpio with --header-image.",
    ),
    (
        "beta_kernel_sha256=3ec1d4ad19b13e5763b13df14cb053e19e031b44a5176759b6883b8ee25bb317\n"
        "beta_dtb_sha256=e2e41e7e323fc5347500a9f2f45752952c238692ddc7488dc2b77de8498a7779",
        "# Beta 2 re-base pins: the proven on-phone v24 kernel and DTB. Rationale\n"
        "# and input hashes are recorded in simplyluma/STATE.md and in the build\n"
        "# manifest next to the image.\n"
        "beta_kernel_sha256=" + KERNEL_V24 + "\n"
        "beta_dtb_sha256=" + DTB_V24,
    ),
    (
        "donor_sha256=57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a",
        "donor_sha256=57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a\n"
        "# This variant never reads the donor boot image, so the pin above is\n"
        "# unused here. Header fields come only from the proven on-phone v24\n"
        "# readback, pinned so a different header is an explicit edit.\n"
        "header_image_sha256=" + HEADER_V24,
    ),
    (
        "#        [--debug --g-serial FILE]",
        "#        [--debug --g-serial FILE]\n"
        "#        --donor-cpio FILE --header-image FILE   (both required here)\n"
        "# --donor-cpio is the reviewed raw donor ramdisk cpio, pinned by\n"
        "# donor_cpio_sha256 below. --header-image supplies only the boot header\n"
        "# fields, never ramdisk bytes, and is pinned by header_image_sha256.",
    ),
    (
        'donor="" kernel="" dtb="" output="" debug="" g_serial=""',
        'donor="" donor_cpio="" header_image="" kernel="" dtb="" output="" debug="" g_serial=""',
    ),
    (
        '    --donor) donor=$(realpath -e "${2:?}"); shift 2 ;;',
        '    --donor) donor=$(realpath -e "${2:?}"); shift 2 ;;\n'
        '    --donor-cpio) donor_cpio=$(realpath -e "${2:?}"); shift 2 ;;\n'
        '    --header-image) header_image=$(realpath -e "${2:?}"); shift 2 ;;',
    ),
    (
        '[ -n "$donor" ] && [ -n "$kernel" ] && [ -n "$dtb" ] && [ -n "$output" ] || fail "missing arguments"',
        '[ -n "$kernel" ] && [ -n "$dtb" ] && [ -n "$output" ] || fail "missing arguments"\n'
        '[ -z "$donor" ] || fail "this Beta 2 variant does not accept --donor"\n'
        '[ -n "$donor_cpio" ] || fail "this Beta 2 variant requires --donor-cpio"\n'
        '[ -n "$header_image" ] || fail "this Beta 2 variant requires --header-image"',
    ),
    (
        'echo "$donor_sha256  $donor" | sha256sum -c --quiet - || fail "$donor is not the pinned donor boot image"',
        'echo "$donor_cpio_sha256  $donor_cpio" | sha256sum -c --quiet - || \\\n'
        '  fail "$donor_cpio is not the pinned raw donor ramdisk cpio"\n'
        'echo "$header_image_sha256  $header_image" | sha256sum -c --quiet - || \\\n'
        '  fail "$header_image is not the pinned Beta 2 header image"',
    ),
    (
        '  fail "$kernel is not the pinned R13+R7 Beta 1.0 Image.gz"',
        '  fail "$kernel does not match the Beta 2 v24 kernel pin"',
    ),
    (
        '  fail "$dtb is not the pinned R13+R7 Beta 1.0 DTB"',
        '  fail "$dtb does not match the Beta 2 v24 DTB pin"',
    ),
    (
        'python3 "$unpack" --boot_img "$donor" --out "$work/in" --format mkbootimg >"$work/args"\n'
        'echo "$donor_ramdisk_sha256  $work/in/ramdisk" | sha256sum -c --quiet - || fail "the donor ramdisk differs from the pinned one"\n'
        '\n'
        '# Remove only the reviewed dormant nested archive. The cleaner refuses any\n'
        '# unexpected input or removed-payload hash and preserves every retained entry.\n'
        'zstd -q -d -c "$work/in/ramdisk" >"$work/donor-original.cpio"\n'
        'echo "$donor_cpio_sha256  $work/donor-original.cpio" | sha256sum -c --quiet - || fail "the uncompressed donor ramdisk differs from the pinned one"',
        '# --header-image contributes only header fields, never ramdisk bytes.\n'
        'python3 "$unpack" --boot_img "$header_image" --out "$work/in" --format mkbootimg >"$work/args"\n'
        'cp "$donor_cpio" "$work/donor-original.cpio"\n'
        'echo "$donor_cpio_sha256  $work/donor-original.cpio" | sha256sum -c --quiet - || fail "the uncompressed donor ramdisk differs from the pinned one"\n'
        '\n'
        '# Remove only the reviewed dormant nested archive. The cleaner refuses any\n'
        '# unexpected input or removed-payload hash and preserves every retained entry.',
    ),
    (
        "DONOR_BOOT_SHA256=%s",
        "HEADER_IMAGE_PIN_SHA256=%s",
    ),
    (
        '"$(sha256sum "$output" | cut -d\' \' -f1)" "$donor_sha256" "$(sha256sum "$kernel" | cut -d\' \' -f1)" \\',
        '"$(sha256sum "$output" | cut -d\' \' -f1)" "$header_image_sha256" "$(sha256sum "$kernel" | cut -d\' \' -f1)" \\',
    ),
    (
        "printf 'KERNEL_PIN_SHA256=%s\\nDTB_PIN_SHA256=%s\\nFLASH_CANDIDATE=false\\nHARDWARE_GATE_PASSED=false\\nPHONE_ACCESSED=false\\n' \\",
        "printf 'INPUT_MODE=donor-cpio\\nHEADER_IMAGE=%s\\nHEADER_IMAGE_SHA256=%s\\nDONOR_CPIO_INPUT=%s\\nDONOR_CPIO_INPUT_SHA256=%s\\n' \\\n"
        "  \"$header_image\" \"$(sha256sum \"$header_image\" | cut -d' ' -f1)\" \\\n"
        "  \"$donor_cpio\" \"$(sha256sum \"$donor_cpio\" | cut -d' ' -f1)\"\n"
        "printf 'KERNEL_PIN_SHA256=%s\\nDTB_PIN_SHA256=%s\\nFLASH_CANDIDATE=false\\nHARDWARE_GATE_PASSED=false\\nPHONE_ACCESSED=false\\n' \\",
    ),
]


def derive():
    src = SOURCE.read_text()
    for old, new in REPLACEMENTS:
        count = src.count(old)
        if count != 1:
            raise SystemExit("generator: expected exactly one match, got %d for: %r" % (count, old[:90]))
        src = src.replace(old, new)
    return src


def main():
    derived = derive()
    if "--check" in sys.argv:
        if not TARGET.exists():
            raise SystemExit("generator: %s is missing; regenerate it" % TARGET)
        if TARGET.read_text() != derived:
            raise SystemExit("generator: %s is stale; regenerate it" % TARGET)
        print("generator: %s is up to date" % TARGET)
        return
    TARGET.write_text(derived)
    # Ensure the generated builder is executable (F4 fix)
    os.chmod(TARGET, 0o755)
    print("generator: wrote %s (%d bytes)" % (TARGET, len(derived)))


main()
