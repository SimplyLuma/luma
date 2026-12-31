# libfprint reatoll source recipe

SPDX-License-Identifier: Apache-2.0

The package uses the official libfprint v1.94.9 archive, not a committed
source tarball:

    https://gitlab.freedesktop.org/libfprint/libfprint/-/archive/v1.94.9/libfprint-v1.94.9.tar.gz
    SHA-256: 6398e7a28c91b3a16ff17e6a577c7a03692a5de509e8def817396f1120823ecf

0001-goodixqsee-driver.patch is the reviewed text patch from the
realme-6-pro-nura R4 driver state, with the Wave-2 (reatoll6) fixes,
the R2 Wave (reatoll7) 0x40B uncommitted-save & supplicant fixes, the
R3-Fix-2 Wave (reatoll8) fingerprint perfection fixes, the R4 Wave
(reatoll9) binary-verified TA-parity fixes (r4-ta-verify-gaps.md), and
the W2 Helium blueprint wave (reatoll10), the reatoll11
supplicant-observability wave (immediate SUPPL_SEND result logging
after each gpfs write, unconditional fs CLOSE logging, and r4 fs
header parity), and the reatoll12 supplicant race/log-cleanup wave.
The reatoll9/reatoll8
content: Q8/GAP-11 memory safety (0x120 HMAC frame + explicit klen bounds check
in gq_transport_boot — was a 9-byte stack overflow; candidate_fids
count clamped to the array — was an OOB read), verified dead-code
removal (gq_supplicant_stop/running/slot_occupied/model_drops, the
no-fid gq_op_dump_1079 variant, write-only struct fields deadline_ms /
seq_at_pre_enroll / armed_alive / last_alive_check_us), Q5/GAP-5
stock-exact 1013 delete (0xbc body, 1013 -> remaining-list parse ->
1015 order, pre-delete 1014/1015 removed, GQ_DEL_HOST/GQ_DEL_PURGE
opt-in with a g_warning on a TA-side no-op), Q4/GAP-4+GAP-8 (GQ_CAP_LEN
0x4ffa0, stock 1016 request fields at +0x4fd4c/+0x4fd65/+0x4fd94 with
memcpy-safe unaligned writes, unused +0x00/+0x04/+0x08 payload markers
zeroed on 1010/1012/1013/1015/1016), Q3/GAP-3 stock-exact 1010
(monotonic u64 operationId @+0x68, 0xFFFFFFFF @+0x70 leaving the TA
screen-on flag untouched), Q6.1/GAP-6 stock 4-attempt 1000 detect retry
loop with the cold-boot 1014 kept, and the R3-Fix-2 Wave (reatoll8)
fingerprint perfection fixes: critical GObject refcount fixes (Crash A/B),
identify_report contract fix, falsified GQ_ESTUDY enroll-guard removal,
dead-code cleanup, resource-leak fixes, race-condition fixes, full 1012
save-response validation (res.result + rsp_fid), post-save 1079
liveness commit probe, supplicant write-path short-write fixes (gpfs
kind==1 write_all + actual-count reply, fs 0x208 write loop,
fsync/close error propagation), DEAD candidate fid g_warning
surfacing, killer warm-1014 fix (gq_group_sag_fires never fires a warm
1014 after a cold-boot pass already ran), v55 1015=1088 fold fix
(additional pass_count==0 condition), exact ground-truth reason
strings, ENROLL_PRE ground-truth alignment,
FP_DEVICE_ERROR_PROTO->GENERAL at all policy/guard refusal sites,
production g_message/g_warning lifecycle logging, and H-1 orphan-slot
warning. Q1/GAP-1 (TA reload) stays NO-GO per the C1 security
invariant and Q6.4 sends no 1018 at gq_close. The reatoll10 wave
(w2-helium-fp-blueprint.md / w2-helium-fp-0x40b-resolution.md,
binary-verified against ta_gf.elf) added: double-1014 cold-boot
table-wipe fix (gq_open resets the loader-pass count BEFORE
gq_transport_boot's cold-boot 1014, never after, so the first claim
skips the destructive warm 1014), removal of the guaranteed false-fail
rsp_fid (payload+0x50) save check (gf_ta_save never writes that offset;
rsp_fid is log-only and last_save_fid latches from enroll_fid only
after res.status==GQ_SUCCESS && res.result==0 AND the post-save 1079
probe returns 0/0), failed-save orphan rollback (a newly-created
finger_0_<slot>.so with no prior file and no _bak is unlinked on a
failed 1012, so a 0x40B cannot poison the disk), empty-registry purge
default ON (opt-out GQ_DEL_PURGE=0; also unlinks auth_token_0.so;
gq_save_guard stays 100% fail-closed), wire-format parity (1007 enroll
gid @+0x60 per GAP-9; 1015 enumerate body 0xb8 -> 0xb4), and
supplicant observability (fs listener replies echo the command ID at
fs_rsp[0..3] per stock libdrmfs; gpfs finger_*/auth_token* writes emit
a production g_message with the previous per-slot/global write
high-water marks for 0x40B forensics; new gq_supplicant_read_mask()
logged as rmask= in the gq_group_reload lines). The reatoll11 wave
reverted the fs_rsp[0..3] command-ID echo (back to a zeroed header, r4
parity), made fs CLOSE (0x209) log unconditionally at g_message with
matched/rc/path, raised unsupported fs commands to g_message, added
gqsupp_last_write_logged to log the SUPPL_SEND result (gen/ok/rc/errno/
rsp/shm) right after gpfs finger/auth_token writes, and corrected the
stale delete warning to note that empty-registry purge defaults ON
(GQ_DEL_PURGE=0 to disable). The reatoll12 wave removes the per-iteration
fs_mem/gpfs_mem zeroing before gqs_recv in supp_serve (supp_setup()
zeroes both shm buffers once and the kernel overwrites sva on every
RECV; zeroing raced against pre-K6 qseecom_tee_listener_service()
copying the reply out of sva, causing 0x209 h=0, missing body reads,
and 0x40B) and lowers the fs CLOSE (0x209) and gpfs SUPPL_SEND
diagnostic logs from g_message back to g_debug while keeping
gpfs_log_write at g_message. All C1 pins in
52-reatoll-goodixqsee-tuning.conf are unchanged (GQ_STUDY_ENROLL=0 etc.
stay until live A/B testing). Its SHA-256 is
5b1ef5f7cb667190b59217f3a340610c8aa165bc81efd5422adf8d0034ca56c5.
It is not a postmarketOS patch. The changed-files manifest pins all 11
post-patch files; the manifest itself has SHA-256
540442650150128932587b2c81dd04a4368e9d6e32d7844bb4353f5ef21bec2d.

Build on native Fedora 44 AArch64:

    scripts/packages/build-libfprint-reatoll.sh /tmp/libfprint-reatoll-build

For an offline build, set LIBFPRINT_SOURCE_ARCHIVE to a local copy of the
official archive. The script verifies the archive, applies the patch to an
independent source copy, checks the post-patch manifest, runs rpmbuild,
and verifies the resulting base-name `libfprint` payload and its migration
`Provides`/`Obsoletes`. The recipe filename and output directory retain the
reatoll suffix for source organization; the RPM name does not. The script
never accesses a phone or installs the package. Binary identity with a
different build host is not claimed.

## Security notes

- **C1 phase 1 — high-level paths removed:** the patch no longer contains
  the epoch-heal, session-recreate, TA-dead recreate, install-verify,
  enroll-heal, dead-table claim recovery, or fresh mid-claim reroll
  functions, gates, and call sites. The write-only TA-dead latch fields and
  setter were removed as well. These paths are removed from the C source,
  not merely compiled out or made to return a constant.
- **Normal operations retained:** claim-start 1014+1015 enumeration,
  `gq_op_authenticate`, identify retry accounting, pre-enroll, enrollment
  and save guards, and the table ground-truth check remain. The shipped
  platform drop-in sets `GQ_FAST_WARM=0`, so the optional fast-warm skip
  cannot bypass that enumeration in the packaged configuration. The initial
  sensor-open/first-claim reset is tracked separately as
  `sensor_reset_pending`; the repeated-claim reset branch and
  `gq_gf_reopen_mode()` were removed, so it is not a mid-claim healing reroll.
- **Low-level boundary:** reatoll9 removed the verified-dead
  `gq_supplicant_stop()` / `gq_supplicant_running()` /
  `gq_supplicant_slot_occupied()` / `gq_supplicant_model_drops()`
  entry points and the no-fid `gq_op_dump_1079()` variant (zero call
  sites, r4-ta-verify-gaps.md Q8); removing the stop entry point
  documents that an in-process TA unload remains impossible. The
  worker's defensive stop-flag reads and directed-signal plumbing are
  retained as low-level primitives inside the serve loop. Some other
  transport shutdown primitives remain as low-level definitions.
  Their retention is not evidence of active call sites or of safe
  removal; this recipe does not claim that all low-level dead code has
  been eliminated. The unused
  TA-dead latch is specifically removed rather than left as write-only state.
- **Privacy boundary:** the reviewed concrete finger IDs and incident
  timestamps in driver comments, plus two diagnostic messages, were generalized
  during the final source regeneration. Study/dump/purge knobs can process
  template data locally and remain administrator-controlled; no upload path or
  hardware privacy validation is claimed.
- **No periodic restart:** `fprintd-heal.service` and `fprintd-heal.timer`
  are absent from shipped platform sources and active spec paths. The
  fprintd drop-in retains `GQ_SESSION_RECREATE=0`, `GQ_EPOCH_HEAL=0`,
  `GQ_SELFHEAL=0`, `GQ_RECREATE_ON_TA_DEAD=0` and `GQ_INSTALL_VERIFY=0` as
  defense-in-depth and as migration protection for older deployed drivers.
  It also sets `GQ_FAST_WARM=0` and legacy `GQ_GF_REOPEN=2` (first-claim
  only for older drivers); the cleaned source no longer reads
  `GQ_GF_REOPEN`. Some knobs may be unused by the cleaned source; the pins
  are not evidence that the corresponding high-level functions still exist.

Static regression tests parse the complete new-file post-images in the
patch and check both removed healing symbols and retained normal operations.
They do not prove fingerprint hardware behavior or lockout persistence.

## Later authorized deployment and physical-finger gate

No phone test or state change was performed by this source edit. After the
reviewed base-name `libfprint`, `fprintd`, `fprintd-pam`, and platform
packages are published and deployment is explicitly authorized, deploy them
through the normal device-repository/rpm-ostree workflow and reboot. The
package migration, not manual `/etc` reconstruction, must remove the old
heal/cal-stage/Wi-Fi-MAC units and stale drop-ins while backing up only the
known legacy paths.

After reboot, verify the deployed unit state before touching enrollment:

    systemctl list-unit-files --no-pager | grep -E 'fprintd-heal|luma-cal-stage|luma-wifi-mac'
    systemctl cat fprintd.service
    grep -R -nE 'GQ_(SESSION_RECREATE|EPOCH_HEAL|SELFHEAL|RECREATE_ON_TA_DEAD|INSTALL_VERIFY|ENROLL_HEAL|FAST_WARM|GF_REOPEN)' \
      /usr/lib/systemd/system/fprintd.service.d /etc/systemd/system/fprintd.service.d 2>/dev/null

The first command must produce no output. The drop-ins must contain the
packaged device permissions, no-idle-exit setting, `=0` security pins for
the healing variables, `GQ_FAST_WARM=0`, and only the documented legacy
`GQ_GF_REOPEN=2` first-claim-only pin; no shipped `GQ_*` setting may re-arm
healing or repeated-claim resets.
Then perform this hardware gate with the user's physical finger:

1. Enroll a genuine finger and confirm normal pre-enroll/enroll/save operation.
2. Unlock repeatedly with that finger, including after an fprintd restart and
   a full reboot.
3. Reject a wrong finger for at least three consecutive no-match claims.
4. Wait more than ten minutes and prove that no timer or background restart
   resets the lockout/epoch.
5. Prove recovery occurs only after an explicit administrative reset, then
   confirm that the genuine finger unlocks again.
6. Test counter persistence across restart/transport close/TA reload only
   under separate explicit approval; do not perform a TA reload merely as a
   routine test.
7. Recheck all shipped and local `GQ_*` drop-ins after testing to ensure no
   variable re-armed a healing path.

Enrollment, unlock, lockout, recovery, and counter-persistence hardware
validation all remain **NOT RUN** until that later authorized phone phase.
