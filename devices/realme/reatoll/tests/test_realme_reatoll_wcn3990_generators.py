# SPDX-License-Identifier: Apache-2.0
"""Privacy, structure and verification tests for WCN3990 generators."""
import importlib.util
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
GENERATORS = ROOT / "docs/devices/reatoll/research/wcn3990/generators"


def load_generator():
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(GENERATORS))
    try:
        spec = importlib.util.spec_from_file_location(
            "reatoll_gen_crnv21", GENERATORS / "gen_crnv21.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(GENERATORS))


gen_crnv21 = load_generator()


def synthetic_local_data():
    tags = {}
    for tag_id, template in gen_crnv21.NVM_TAGS:
        payload = bytes((tag_id + index) % 256 for index in range(len(template)))
        if tag_id == gen_crnv21.BD_ADDR_TAG and payload == bytes(len(payload)):
            payload = bytes([1]) + payload[1:]
        tags[str(tag_id)] = payload.hex()
    return {
        "nvm_tags": tags,
        "section2": bytes(index % 256 for index in range(len(gen_crnv21.SECTION2_DATA))).hex(),
    }


def parse_structure(data):
    tags = []
    offset = 8
    for _ in gen_crnv21.NVM_TAGS:
        tag_id, length = struct.unpack_from("<HH", data, offset)
        start = offset + 12
        tags.append((tag_id, data[start:start + length]))
        offset = start + length
    section_length = struct.unpack_from("<I", data, offset)[0] >> 8
    section2 = data[offset + 4:offset + 4 + section_length]
    return tags, section2


class ReatollWcn3990Generators(unittest.TestCase):
    def test_default_is_a_complete_zeroed_nondeployable_structure(self):
        data = gen_crnv21.generate()
        self.assertEqual(len(data), 4587)
        tags, section2 = parse_structure(data)
        self.assertEqual(len(tags), 44)
        for tag_id, payload in tags:
            self.assertEqual(payload, bytes(len(payload)), f"tag {tag_id}")
        self.assertEqual(tags[0], (gen_crnv21.BD_ADDR_TAG, bytes(6)))
        self.assertEqual(section2, bytes(1000))
        template = (GENERATORS / "crnv21_data.py").read_text()
        self.assertIn("zeroed", template)
        self.assertNotIn("bytes([", template)

    def test_legacy_bd_addr_override_changes_only_tag_two(self):
        canonical = bytes(range(1, 7))
        baseline = gen_crnv21.generate()
        customized = gen_crnv21.generate(canonical)
        self.assertEqual(len(customized), len(baseline))
        self.assertEqual(customized[20:26], canonical[::-1])
        differences = [
            index for index, (left, right) in enumerate(zip(baseline, customized))
            if left != right
        ]
        self.assertEqual(differences, list(range(20, 26)))

    def test_local_override_parser_rejects_placeholders(self):
        with self.assertRaises(ValueError):
            gen_crnv21.parse_bd_addr(":".join(["00"] * 6))
        synthetic = ":".join(f"{octet:02x}" for octet in range(1, 7))
        self.assertEqual(gen_crnv21.parse_bd_addr(synthetic), bytes(range(1, 7)))

    def test_complete_local_input_replaces_every_payload(self):
        raw = synthetic_local_data()
        normalized = gen_crnv21.validate_local_data(raw)
        data = gen_crnv21.generate(local_data=raw)
        tags, section2 = parse_structure(data)
        for tag_id, payload in tags:
            self.assertEqual(payload, normalized["nvm_tags"][tag_id])
        self.assertEqual(section2, normalized["section2"])

    def test_incomplete_or_invalid_local_input_is_rejected(self):
        raw = synthetic_local_data()
        missing = dict(raw)
        missing["nvm_tags"] = dict(raw["nvm_tags"])
        missing["nvm_tags"].pop("22")
        with self.assertRaisesRegex(ValueError, "missing NVM tag IDs"):
            gen_crnv21.validate_local_data(missing)
        wrong_length = synthetic_local_data()
        wrong_length["nvm_tags"]["22"] = "00"
        with self.assertRaisesRegex(ValueError, "expected"):
            gen_crnv21.validate_local_data(wrong_length)
        with self.assertRaises(ValueError):
            gen_crnv21.generate(bd_addr=bytes(range(1, 7)), local_data=raw)

    def make_copy(self, root):
        destination = root / "generators"
        shutil.copytree(
            GENERATORS,
            destination,
            ignore=shutil.ignore_patterns("build", "blobs", "__pycache__"),
        )
        result = subprocess.run(
            ["make", "-s", "all"], cwd=destination, text=True, capture_output=True
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (destination / "blobs").mkdir()
        return destination

    def run_verify(self, directory, *args):
        return subprocess.run(
            ["make", "-s", "verify", *args],
            cwd=directory,
            text=True,
            capture_output=True,
        )

    def test_make_verify_match_and_mismatch_exit_status(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = self.make_copy(Path(temporary))
            reference = directory / "blobs/firmware-5.bin"
            generated = directory / "build/firmware-5.bin"
            shutil.copyfile(generated, reference)
            match = self.run_verify(directory)
            self.assertEqual(match.returncode, 0, match.stdout + match.stderr)
            data = bytearray(reference.read_bytes())
            data[0] ^= 1
            reference.write_bytes(data)
            mismatch = self.run_verify(directory)
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn("firmware-5.bin: DIFFERS", mismatch.stdout + mismatch.stderr)

    def test_make_verify_complete_crnv21_local_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = self.make_copy(root)
            raw = synthetic_local_data()
            local_json = root / "local-crnv21.json"
            local_json.write_text(json.dumps(raw))
            reference = directory / "blobs/crnv21.bin"
            reference.write_bytes(gen_crnv21.generate(local_data=raw))
            match = self.run_verify(directory, f"CRNV21_JSON={local_json}")
            self.assertEqual(match.returncode, 0, match.stdout + match.stderr)
            self.assertIn("crnv21.bin: BYTE-IDENTICAL", match.stdout + match.stderr)
            data = bytearray(reference.read_bytes())
            data[-1] ^= 1
            reference.write_bytes(data)
            mismatch = self.run_verify(directory, f"CRNV21_JSON={local_json}")
            self.assertNotEqual(mismatch.returncode, 0)
            self.assertIn("crnv21.bin: DIFFERS", mismatch.stdout + mismatch.stderr)


if __name__ == "__main__":
    unittest.main()
