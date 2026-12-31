# SPDX-License-Identifier: Apache-2.0
# Official libfprint 1.94.9 plus the committed reatoll goodixqsee text
# patch. The GF3626 fingerprint sensor on the Realme 6 Pro is served by
# the stock Goodix QSEE trustlet through the qseecom TEE (kernel
# goodix_fp_tee module). Match-on-chip: no templates leave the secure
# world. The driver originates from the realme-6-pro-nura R4 tree; it is
# not a postmarketOS driver. Build only this driver.
#
# Base-named replacement (decision 2026-12-19): [device_repo] replace in
# devices/realme/reatoll/device.toml:78 asks for the base package names
# libfprint, fprintd and fprintd-pam, and scripts/devices/build-device-kit.py
# :69-72,124-133 matches exact RPM %{NAME} values - Provides alone cannot
# satisfy it. The base name is the replacement; the two tags below keep an
# installed libfprint-reatoll upgradable.
Name:           libfprint
Version:        1.94.9
Release:        1.luma.reatoll12%{?dist}
Summary:        Toolkit to add fingerprint support, with the reatoll Goodix QSEE driver
License:        LGPL-2.1-or-later
URL:            https://gitlab.freedesktop.org/libfprint/libfprint
Source0:        https://gitlab.freedesktop.org/libfprint/libfprint/-/archive/v%{version}/libfprint-v%{version}.tar.gz
Source1:        libfprint-reatoll-1.94.9-changed-files.sha256
Patch0:         0001-goodixqsee-driver.patch

Provides:       libfprint-reatoll = %{version}-%{release}
Obsoletes:      libfprint-reatoll <= %{version}-%{release}

BuildRequires:  gcc
BuildRequires:  glib2-devel
BuildRequires:  libgusb-devel
BuildRequires:  libgudev-devel
BuildRequires:  meson
BuildRequires:  ninja-build
BuildRequires:  pixman-devel
BuildRequires:  systemd-devel

%description
Official libfprint with the goodixqsee driver for the Realme 6 Pro
GF3626 fingerprint sensor: a udev-class driver that talks to the stock
Goodix trustlet through the qseecom TEE char devices, with on-chip
template storage. This package carries the base name libfprint in the device
repository (same soname), so the kit replaces the distribution library with
"rpm-ostree override replace --from repo=luma-realme-reatoll".

%package devel
Summary:        Development files for the Goodix-enabled libfprint
Requires:       libfprint = %{version}-%{release}
Provides:       pkgconfig(libfprint-2) = %{version}

%description devel
Headers and the libfprint-2 pkg-config file of the Goodix-enabled libfprint,
so fprintd builds against the driver it runs with. The runtime package stays
header-free.

%prep
%setup -q -n libfprint-v%{version}
%patch -P 0 -p1

%build
%meson -Ddrivers=goodixqsee -Dintrospection=false -Ddoc=false -Dgtk-examples=false -Dinstalled-tests=false -Dudev_rules=disabled -Dudev_hwdb=disabled
%meson_build

%install
%meson_install
# The devel subpackage owns the headers and the pkg-config file; the runtime
# package stays header-free (no auto-generated pkgconfig() requires).
find %{buildroot} -type f -o -type l | sed 's|^%{buildroot}||' > filelist.txt
# Runtime-only package (override-replace target, reatoll1.2 precedent):
# no pkgconfig file, no headers, so rpm generates no pkgconfig() requires
# the runtime image cannot satisfy.
grep -v -e '/pkgconfig/' -e '/usr/include/' filelist.txt > filelist.tmp && mv filelist.tmp filelist.txt

%check
# Pin every file changed by the text patch against the reviewed manifest.
sha256sum --check --strict --quiet %{SOURCE1}
test -f %{buildroot}%{_libdir}/libfprint-2.so.2
strings %{buildroot}%{_libdir}/libfprint-2.so.2 > libfprint.strings
grep -q goodixqsee libfprint.strings

%files -f filelist.txt

%files devel
%{_includedir}/libfprint-2/
%{_libdir}/pkgconfig/libfprint-2.pc

%changelog
* Mon Dec 28 2026 Luma OS reatoll editors - 1.94.9-1.luma.reatoll12
- reatoll12 supplicant race fix and diagnostic log cleanup:
  * supp_serve: stop zeroing fs_mem/gpfs_mem before gqs_recv.
    supp_setup() zeroes both buffers once and the kernel overwrites
    sva on every RECV; zeroing after SUPPL_SEND raced against pre-K6
    qseecom_tee_listener_service() copying the reply out of sva,
    causing 0x209 h=0, missing body reads, and 0x40B.
  * Lower the fs CLOSE (0x209) and gpfs SUPPL_SEND diagnostic logs
    from g_message back to g_debug; keep gpfs_log_write at g_message.

* Sun Dec 27 2026 Luma OS reatoll editors - 1.94.9-1.luma.reatoll11
- reatoll11 driver observability/parity fixes:
  * Revert the fs_rsp[0..3] command-ID echo in fs_service (back to a
    zeroed header, r4 parity).
  * fs_service CLOSE (0x209): compute matched, drop only when matched,
    and always log at g_message with h/matched/rc/path.
  * Unsupported fs command fallback now logs at g_message.
  * Add gqsupp_last_write_logged so gpfs finger/auth_token writes log
    the SUPPL_SEND result (gen/ok/rc/errno/rsp/shm) right after send.
  * Update stale delete warning to note empty-registry purge defaults
    ON (GQ_DEL_PURGE=0 to disable).

* Sun Dec 27 2026 Luma OS reatoll editors - 1.94.9-1.luma.reatoll10
- W2 Helium blueprint wave (w2-helium-fp-blueprint.md /
  w2-helium-fp-0x40b-resolution.md, binary-verified against ta_gf.elf):
  * Fix 1 — double-1014 cold-boot table wipe: gq_open() now resets the
    loader-pass count BEFORE gq_transport_boot() sends the cold-boot
    1014 (never after), so the boot pass counts as pass=1 and the first
    claim's gq_group_reload("claim") skips the destructive warm 1014
    that used to memset the slot table (0x15554) on every cold boot.
  * Fix 2 — guaranteed false-fail removed: the 1012 save no longer
    rejects on rsp_fid (payload+0x50) — binary-verified gf_ta_save never
    writes that offset, so rsp_fid is always 0 and the old check
    false-failed every healthy result=0 save. rsp_fid stays fp_dbg-logged
    only; last_save_fid is now latched from enroll_fid only after
    res.status==GQ_SUCCESS && res.result==0 AND the post-save 1079 commit
    probe returns 0/0.
  * Fix 3 — failed-save orphan rollback: before the 1012 save (and the
    optional 1086 study pair) the driver snapshots the finger write seq
    and the on-disk finger_0_<slot>.so mask; on a failed save
    (res.result != 0 or non-live post-save 1079) a newly-created
    finger_0_<slot>.so with no prior file and no _bak is unlinked and
    the occupancy model is updated, so a 0x40B can no longer poison the
    disk and trip the fail-closed save guard on the next enroll.
  * Fix 4 — empty-registry purge default ON (opt-out GQ_DEL_PURGE=0):
    deleting the last finger on a 1013 table miss now also purges
    orphaned finger_0_*.so / finger_0_*_bak.so / auth_token_0.so, so the
    device can never get permanently bricked in
    GQ_SAVE_REFUSE_ORPHAN_FILES. gq_save_guard() stays 100% fail-closed.
  * Fix 5 — wire-format parity: 1007 enroll gid @+0x60 (was +0x0c,
    GAP-9, binary-verified gf_ta_enroll @ 0x1497a); 1015 enumerate
    request body 0xb8 -> 0xb4 (exact stock wire size 0x8c + 10*4).
  * Fix 6 — supplicant observability: fs listener (0x0a) replies echo
    the command ID at fs_rsp[0..3] (stock libdrmfs parity); gpfs
    finger_*/auth_token* writes emit a production g_message with
    name/slot/op/off/len/written/bak and the previous per-slot/global
    write high-water marks (0x40B forensics without
    G_MESSAGES_DEBUG=all); new gq_supplicant_read_mask() (load_seq >
    pass_seq) logged as rmask= in the gq_group_reload lines.
  * C1 compliance: all forbidden symbols/strings remain absent, all
    required call sites intact, all 52-reatoll-goodixqsee-tuning.conf
    pins unchanged (GQ_STUDY_ENROLL=0 etc. stay until live A/B testing).

* Sat Dec 26 2026 Luma OS reatoll editors - 1.94.9-1.luma.reatoll9
- R4 Wave (r4-ta-verify-gaps.md binary-verified GO/NO-GO blueprint):
  * Q8/GAP-11 memory safety: gq_transport_boot HMAC frame enlarged to
    0x120 with an explicit klen bounds check (was a 9-byte stack
    overflow at klen > 236); identify candidate_fids count clamped to
    the array (was an OOB read via n_candidate_fids).
  * Q8 dead-code removal (verified zero call sites): gq_supplicant_stop,
    gq_supplicant_running, gq_supplicant_slot_occupied,
    gq_supplicant_model_drops, the no-fid gq_op_dump_1079 variant, and
    the write-only struct fields (deadline_ms, seq_at_pre_enroll,
    armed_alive, last_alive_check_us).
  * Q5/GAP-5 stock-exact 1013 delete: 0xbc body, gid/fid only, remaining
    count/fid/gid list parsed and logged; order is now 1013 -> parse ->
    1015 with the pre-delete 1014/1015 removed; GQ_DEL_HOST/GQ_DEL_PURGE
    are explicit opt-in (the TA deletes both template files itself on a
    live table) and a TA-side no-op delete logs a g_warning.
  * Q4/GAP-4+GAP-8: GQ_CAP_LEN 0x50000 -> 0x4ffa0 (exact TA memset
    size); stock 1016 request fields at +0x4fd4c/+0x4fd65 (unaligned,
    memcpy-safe write)/+0x4fd94; unused +0x00/+0x04/+0x08 payload
    markers zeroed on 1010/1012/1013/1015/1016 (no TA handler reads
    them, binary-verified per handler).
  * Q3/GAP-3 stock-exact 1010 authenticate: gid @+0x60, monotonic
    non-zero u64 operationId @+0x68, 0xFFFFFFFF @+0x70 (leaves the TA
    screen-on flag untouched; was op_id=1 forcing screen-on=1).
  * Q6.1/GAP-6: stock 4-attempt 1000 detect retry loop (countdown at
    +0x200, chip reset + 5 ms between attempts); the single cold-boot
    1014 is kept (group-init flag, prevents the 1015->1088 fold).
  * Q1/GAP-1 stays NO-GO (no TA reload path; C1 invariant, binary-
    verified anti-bruteforce counter reset) and Q6.4: no 1018 at
    gq_close (status quo preserved).
  * Q2/GAP-2 is config-only (platform package): all study/stitch/
    liveness knobs pinned to 0 in 52-reatoll-goodixqsee-tuning.conf.

* Sat Dec 26 2026 Luma OS reatoll editors - 1.94.9-1.luma.reatoll8
- R3-Fix-2 Wave (orchestrator R3-Fix-2, fingerprint perfection):
  * Fix 1 — killer warm-1014: gq_group_sag_fires() now NEVER fires a
    warm 1014 when gq_supplicant_pass_count() > 0 (a cold-boot loader
    pass already ran in this TA instance; a warm 1014 memsets the slot
    table at 0x15554 and wipes the RAM matcher list at 0x1535c and can
    NEVER rebuild them — this is the exact mechanism that killed the TA
    table at 10:51:40 when gq_delete() called gq_group_reload("remove")).
    1014 fires ONLY when pass_count == 0 && !table_alive().
  * Fix 2 — gq_table_ground_truth(): the v55 1015=1088 cold-instance
    fold now also requires pass_count == 0 (fwrite_seq tracks gpfs
    WRITES only; a boot pass that loaded finger_0_0.so from MAIN without
    rewriting _bak leaves fwrite_seq==0 on a LIVE table). When 1079+103
    already CONFIRMED every fid, the 1088 fold cannot override that
    positive evidence. The function now captures an exact reason string
    (nf, nl_1079, cmd103_hits, cmd103_count, st1015, pass_count,
    fwrite_seq) emitted in both the g_warning log and the GError message
    — the hardcoded "(1079 0/0 + 103/1015)" literal is gone.
  * Fix 3 — gq_enroll_guard() aligned with gq_table_ground_truth(): if
    reg.n_fids > 0, the full ground-truth check runs at ENROLL_PRE so a
    genuinely dead TA table fails FAST before the user presses 15 times.
  * Fix 4 — UX error class: all policy/guard refusal sites now use
    FP_DEVICE_ERROR_GENERAL (fprintd: enroll-unknown-error, no re-claim
    storm) instead of FP_DEVICE_ERROR_PROTO (bogus enroll-disconnected).
    PROTO is kept ONLY for the genuine post-save 1079 probe transport
    failure.
  * Fix 5 — production logging: single-line g_message/g_warning at every
    lifecycle milestone (group-reload fire/skip, ground-truth verdict,
    save-guard allow/refuse with exact reason, enroll-guard verdict,
    enroll-save commit verified, FIX-D decline, ghost risk) so
    journalctl -u fprintd is diagnostic without G_MESSAGES_DEBUG=all.
  * Fix 6 — hole H-1: valid > reg.n_fids orphan template files now emit
    a loud g_warning with the orphan slot count. Analysis documented in
    code: find_slot(mode=2) picks a free TA table slot; an orphan on an
    unloaded slot is harmlessly overwritten, an orphan on a loaded slot
    is skipped — no enrolled finger is ever clobbered. Not blocked.
  * Preserved: all C1 security pins, screen-off unlock path
    (gq_op_authenticate, IRQ 157/netlink, GQ_PUMP_MODE=burst,
    GQ_IDENTIFY_RETRIES=3, GQ_VERIFY_WINDOW=120), v50/v60
    GQ_GROUP_SAG=smart, F2-v4 gq_save_guard() fail-closed backstop, R2
    Wave 0x40B fixes, and both Wave-2 SIGSEGV fixes.

* Sat Dec 26 2026 Luma OS reatoll editors - 1.94.9-1.luma.reatoll7
- R2 Wave (orchestrator R2-Fix-1, 0x40B uncommitted-save & supplicant fixer):
  * Fix 1 — ENROLL_SAVE now validates the 1012 save response fully:
    res.result (where gf_ta_save's return code travels per
    w24-ws4-write-without-add.md §1.5) AND rsp_fid (payload+0x50) are
    checked, not just res.status. The 0x40B (1035) post-write short-count
    failure — where the supplicant persisted the full finger_0_N.so but
    the TA's gxfile_write returned short, so gf_ta_save removed the fid
    from the RAM matcher list at 0x16fc4 and returned 1035 — can no longer
    masquerade as success. The 1086 study result is captured and logged;
    when GQ_STUDY_ENROLL=1 and the 1086 internal gf_ta_save already
    committed (result==0), the subsequent 1012 hitting the status==2 gate
    is correctly NOT treated as a failure.
  * Fix 2 — post-save 1079 liveness commit probe: after the study+save
    sequence and BEFORE gq_write_uid_file/fpi_device_enroll_complete, the
    read-only 1079 dump on self->enroll_fid authoritatively asks the TA
    whether the fid is live in its RAM matcher list (v53 semantics:
    status==0 && result==0). A 1047 (absent — uncommitted, e.g. after a
    0x40B save failure) emits a loud g_warning and fails the enroll
    cleanly via fpi_ssm_mark_failed, so no zombie print is persisted.
  * Fix 3 — supplicant write-path bugs: the gpfs kind==1 write handler now
    loops on partial write(2) and replies the ACTUAL written byte count
    (was: blindly echoed the requested length, masking short host writes
    from the TA's gxfile_write size check); the fs listener 0x208 WRITE
    handler loops on partial writes; fsync() and close() errors on
    finger_0_*.so writes are now checked and propagated.
  * Fix 4 — DEAD candidate fids (1079 result=1047, absent from TA RAM
    matcher list) are now surfaced at g_warning level in the claim-time
    GQ_LIVENESS probe, making uncommitted/dead fingers visible in
    production logs without G_MESSAGES_DEBUG=all. Read-only; no auto-delete.
  * Preserved: screen-off unlock path (gq_op_authenticate, IRQ 157/netlink,
    GQ_PUMP_MODE=burst, GQ_IDENTIFY_RETRIES=3, GQ_VERIFY_WINDOW=120,
    persistent TA session), v50 GQ_GROUP_SAG=smart, F2-v4 gq_save_guard(),
    all C1 security pins, and both Wave-2 SIGSEGV fixes (g_object_ref(print)
    in gq_enroll_ssm_done, plain FpPrint *print in gq_delete).

* Fri Dec 26 2026 Luma OS reatoll editors - 1.94.9-1.luma.reatoll6
- Wave-2 FP driver fix (orchestrator wave 2, agent FP-Driver-Fix):
  * Crash A (SEGV): gq_enroll_ssm_done passed a transfer-none (borrowed)
    FpPrint from fpi_device_get_enroll_data() to fpi_device_enroll_complete()
    which is transfer-full — added the missing g_object_ref(), matching
    synaptics.c:998 and goodixmoc/goodix.c:1005. Fixes enroll_data_free
    double-unref/UAF (coredump PID 13918).
  * Crash B (SEGV): gq_delete wrapped the transfer-none result of
    fpi_device_get_delete_data() in g_autoptr(FpPrint), causing a
    double-unref/UAF in fprintd's delete_enrolled_fingers — changed to a
    plain borrowed FpPrint*, matching synaptics.c and goodixmoc/goodix.c.
    Fixes 3 coredumps (PIDs 6918, 13761, 13874).
  * B-03: gq_verify_report_match passed the same gallery pointer as both
    @match (transfer none) and @print (transfer floating, "will be
    different") to fpi_device_identify_report() — now passes the gallery
    match as @match and NULL as @print (match-on-chip: no separate scanned
    print exists), fixing fprintd's enroll duplicate-check semantics.
  * RC-1/B-02: removed the falsified v44 GQ_ESTUDY refusal block from
    gq_enroll_guard() — the project's own RE (slot-assignment.md Session
    10) exonerated the 1086 study ("CLOBBER #4 happened with GQ_ESTUDY=0").
    The liveness check, slot-count sanity check, F2-v4 gq_save_guard()
    fail-closed backstop, and v50 GQ_GROUP_SAG=smart slot-table
    preservation are all retained. Multi-finger enrollment now works.
  * Retired the GQ_ESTUDY knob entirely (gq_estudy_on() removed); the v54
    GQ_STUDY_ENROLL study pair is the single enroll-time study control.
  * Dead code removed: gq_op_save2() (landmine: GQ_CMD_SAVE2==1013==REMOVE),
    gq_transport_unload_ta()/gq_transport_shutdown_ta()/
    gq_transport_force_cold() (zero call sites, unreachable on live phone),
    gq_op_common_1086(), gq_telemetry()+globals, gq_dump_verdict()+globals,
    gq_op_state_1080()/gq_op_algo_dump_1080(), GQ_DUMP_FID//tmp/gqdump-*.bin
    write blocks, GQ_DEBUG_1093 probe, gq_se_trend_on().
  * Resource leaks fixed: shm name mappings (np/nc) now stored in
    GqTransport and munmap'd in gq_transport_close() (L-01); gf_fd closed
    on sensor_open() ioctl failure (L-03); fd_c/fd_p closed on
    tee_open_devs() partial failure (L-04); full cleanup on
    gq_transport_init() partial failure (L-02).
  * Race conditions fixed: poll-timeout GSource handles stored in the
    device struct and destroyed on SSM completion before the SSM pointer
    is cleared (R-01); supp_teardown() now runs under supp_mutex in
    gq_supplicant_stop() (R-03); v54 file-scope statics moved into the
    FpiDeviceGoodixQsee instance struct (R-05).
  * Preserved: screen-off unlock path (gq_op_authenticate, IRQ 157/netlink,
    GQ_PUMP_MODE=burst, GQ_IDENTIFY_RETRIES=3, GQ_VERIFY_WINDOW=120,
    persistent TA session).

* Thu Dec 24 2026 Luma OS reatoll editors - 1.94.9-1.luma.reatoll5
- Unified beta2 merge: keep the remediated C1-cleaned driver patch and its
  regenerated 11-file manifest (healing functions removed at the source),
  keep the devel subpackage, and sort above the never-deployed agent
  reatoll4. C1 phase 1: remove high-level epoch/session/TA-dead/install/enroll
  healing functions, gates and call sites, plus fresh mid-claim TA rerolls,
  while preserving identify retries and normal claim/enroll operations.

* Sat Dec 19 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll4
- Ship under the base package name libfprint so [device_repo] replace can
  select it (build-device-kit.py compares exact RPM %%{name}); Provide and
  Obsolete libfprint-reatoll for the kit transition. Add the libfprint-devel
  subpackage fprintd must build against.

* Thu Dec 17 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll3
- Publish the reproducible source recipe: official v1.94.9 archive,
  committed goodixqsee text patch and an 11-file post-patch SHA-256
  manifest. Correct the provenance: the driver comes from the
  realme-6-pro-nura R4 tree, not postmarketOS. No binary payload is
  committed and binary identity with a different build host is not claimed.

* Sat Dec 12 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll2
- reatoll2: nura r4 driver state (goodixqsee.c 3bd0765b, transport v53 close-session
  fix, embedded supplicant map_path v3.1); %check now hard-requires goodixqsee

* Sat Dec 05 2026 Davide Ariel Rossolato <dev@arielrossolato.gl.ch> - 1.94.9-1.luma.reatoll1
- goodixqsee driver for the Realme 6 Pro GF3626, reatoll device kit
