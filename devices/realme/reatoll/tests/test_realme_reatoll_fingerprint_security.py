# SPDX-License-Identifier: Apache-2.0
"""Static C1 regressions; phone lockout persistence still needs deployment testing."""
import re
import unittest
from pathlib import Path

DEVICE = Path(__file__).resolve().parents[1]
ROOT = DEVICE.parents[2]
PATCH = ROOT / "patches/libfprint/reatoll/0001-goodixqsee-driver.patch"
DROPIN = ROOT / "src/luma-reatoll-platform/root/usr/lib/systemd/system/fprintd.service.d/52-reatoll-goodixqsee-tuning.conf"
PLATFORM_SPEC = ROOT / "packaging/rpm/luma-reatoll-platform.spec"
UNITS = ROOT / "src/luma-reatoll-platform/root/usr/lib/systemd/system"


def new_file_postimage(relative: str) -> str:
    """Return the complete post-image of a file created by the driver patch."""
    patch = PATCH.read_text()
    marker = f"diff --git a/{relative} b/{relative}\n"
    if patch.count(marker) != 1:
        raise AssertionError(f"missing or duplicate patch section: {relative}")
    section = patch.split(marker, 1)[1].split("diff --git ", 1)[0]
    if "new file mode " not in section:
        raise AssertionError(f"not a new-file patch: {relative}")
    lines = section.splitlines()
    hunk = next(line for line in lines if line.startswith("@@ "))
    match = re.fullmatch(r"@@ -0,0 \+1,(\d+) @@", hunk)
    if not match:
        raise AssertionError(f"unexpected new-file hunk: {hunk}")
    added = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
    if len(added) != int(match.group(1)):
        raise AssertionError(f"new-file hunk count mismatch: {relative}")
    return "\n".join(added) + "\n"


class FingerprintSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = new_file_postimage("libfprint/drivers/goodixqsee/goodixqsee.c")
        cls.header = new_file_postimage("libfprint/drivers/goodixqsee/goodixqsee.h")
        cls.transport_source = new_file_postimage("libfprint/drivers/goodixqsee/goodixqsee_transport.c")
        cls.transport_header = new_file_postimage("libfprint/drivers/goodixqsee/goodixqsee_transport.h")
        cls.dropin = DROPIN.read_text()
        cls.active_spec = PLATFORM_SPEC.read_text().split("%changelog", 1)[0]

    def test_healing_and_recreate_paths_are_removed(self):
        for name in (
            "gq_epoch_heal_on",
            "gq_epoch_rejects",
            "gq_epoch_claim_no_match",
            "gq_session_recreate_on",
            "gq_session_recreate",
            "gq_recreate_on_ta_dead",
            "gq_install_verify_on",
            "gq_install_verify",
            "gq_dead_table_at_claim",
            "gq_valid_finger_files",
            "gq_consume_ta_dead",
            "gq_reload_fresh",
            "gq_enroll_heal_on",
            "gq_midclaim_reroll",
            "recreated_this_op",
            "recreate_count",
            "consec_no_match_claims",
            "epoch_live_at_start",
            "enroll_restarts",
            "enroll_progress_us",
            "mid_rerolls",
            "last_reroll_us",
            "last_activity_us",
            "GQ_ENROLL_HEAL_MAX",
            "GQ_ENROLL_STALL_S",
            "GQ_REROLL_IDLE_S",
            "claim-after-recreate",
            "enroll-after-recreate",
        ):
            self.assertNotIn(name, self.source, name)
            self.assertNotIn(name, self.header, name)

    def test_repeated_claim_reset_and_dead_latch_are_removed(self):
        for name in (
            "gq_gf_reopen_mode",
            "GQ_GF_REOPEN",
            "claim (every-claim mode)",
            "ta_dead_pending",
            "ta_dead_cmd",
            "ta_dead_result",
            "self-heal",
            "enroll-heal",
        ):
            for postimage in (
                self.source,
                self.header,
                self.transport_source,
                self.transport_header,
            ):
                self.assertNotIn(name, postimage, name)

    def test_private_incident_identifiers_are_not_in_driver_postimages(self):
        private_values = (
            "dab71d56", "fe1ab369", "fb73056b", "75703d0b",
            "69a8916f", "6f91a869", "1d95b464", "227a857a", "b35b1748",
            "18:36", "18:22", "16:29", "2026-11-20", "2026-11-27",
            "2026-11-29", "2026-11-30",
        )
        for relative in (
            "libfprint/drivers/goodixqsee/goodixqsee.c",
            "libfprint/drivers/goodixqsee/goodixqsee.h",
            "libfprint/drivers/goodixqsee/goodixqsee_supplicant.c",
            "libfprint/drivers/goodixqsee/goodixqsee_supplicant.h",
            "libfprint/drivers/goodixqsee/goodixqsee_transport.c",
            "libfprint/drivers/goodixqsee/goodixqsee_transport.h",
        ):
            postimage = new_file_postimage(relative)
            for value in private_values:
                self.assertNotIn(value, postimage, f"{relative}: {value}")

    def test_normal_claim_and_enroll_operations_remain(self):
        for required in (
            'gq_group_reload (t, "claim");',
            "gq_op_enumerate_1015 (t, &ef, &en, eg, NULL, &eerr)",
            "gq_op_authenticate (t, 0, 1, &res, &error)",
            "self->identify_retries++",
            "gq_op_pre_enroll (t, &nonce, &res, &error)",
            "gq_enroll_guard (t, &guard_err)",
            "gq_save_guard (self, t, &guard_err)",
            "gq_table_ground_truth (t, &nf, &nl, gt_reason)",
            "self->sensor_reset_pending = TRUE;",
        ):
            self.assertIn(required, self.source, required)

    def test_defense_in_depth_environment_pins(self):
        for knob in (
            "GQ_SESSION_RECREATE",
            "GQ_EPOCH_HEAL",
            "GQ_SELFHEAL",
            "GQ_RECREATE_ON_TA_DEAD",
            "GQ_INSTALL_VERIFY",
        ):
            self.assertIn(f"Environment={knob}=0", self.dropin)

    def test_reatoll10_study_liveness_pins(self):
        """R4 (r4-ta-verify-gaps.md Q2, binary-verified GO): the whole
        study/stitch/liveness command class is pinned off in the drop-in.
        GQ_LIVENESS=0 skips only the claim-time candidate 1079 probe loop;
        the enroll safety checks (gq_table_ground_truth and the post-save
        1079 commit probe) call gq_op_dump_1079_fid directly and stay armed.
        The screen-off unlock settings must remain intact. reatoll10 keeps
        every pin unchanged (live A/B testing pending)."""
        for knob in (
            "GQ_STUDY_MATCH",
            "GQ_STUDY_FAIL",
            "GQ_STUDY_ENROLL",
            "GQ_STITCH",
            "GQ_LIVENESS",
            "GQ_STUDY_1079",
        ):
            self.assertIn(f"Environment={knob}=0", self.dropin)
        for pin in (
            "Environment=GQ_PUMP_MODE=burst",
            "Environment=GQ_IDENTIFY_RETRIES=3",
            "Environment=GQ_VERIFY_WINDOW=120",
        ):
            self.assertIn(pin, self.dropin)

    def test_claim_enumeration_and_legacy_reset_pins(self):
        self.assertIn("Environment=GQ_FAST_WARM=0", self.dropin)
        self.assertIn("Environment=GQ_GF_REOPEN=2", self.dropin)
        for path in UNITS.glob("fprintd.service.d/*.conf"):
            text = path.read_text()
            self.assertNotIn("Environment=GQ_FAST_WARM=1", text, str(path))
            self.assertNotIn("Environment=GQ_GF_REOPEN=1", text, str(path))
        self.assertIn("Environment=GQ_FAST_WARM=0", self.active_spec)
        self.assertIn("Environment=GQ_GF_REOPEN=2", self.active_spec)

    def test_restart_units_and_active_spec_paths_are_removed(self):
        self.assertFalse((UNITS / "fprintd-heal.service").exists())
        self.assertFalse((UNITS / "fprintd-heal.timer").exists())
        self.assertNotIn("fprintd-heal", self.active_spec)
        self.assertNotIn("try-restart fprintd", self.active_spec)


if __name__ == "__main__":
    unittest.main()
