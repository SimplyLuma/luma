#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Public source checks shared by contributor checkouts and source-drop admission.
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo_root"
git rev-parse --is-inside-work-tree >/dev/null
export PYTHONDONTWRITEBYTECODE=1
# Keep this contract about the converged public product. Private lab handoffs
# and separate Creative/Office sources are not inputs to a public build.
for path in README.md BUILDING.md CONTRIBUTING.md SECURITY.md LICENSE.md \
  config/desktop/inputs.env config/mobile/phosh-source.env \
  src/luma-search/luma-search-service \
  docs/developer/kit/lumaui-deviations.md; do
  test -s "$path" || { printf 'Required public source file missing: %s\n' "$path" >&2; exit 1; }
done
git diff --check
tools/check-rpm2cpio-pipe.sh
python3 -B -m unittest tests.unit.test_luma_notes_store tests.unit.test_settings_phone_scroll_hint tests.unit.test_luma_appkit \
  tests.unit.test_luma_appkit_conformance tests.unit.test_luma_appkit_families.KitGuard \
  tests.unit.test_desktop_targets tests.unit.test_desktop_package_matrix tests.unit.test_desktop_profiles tests.unit.test_desktop_namespaces tests.unit.test_desktop_ci_changed \
  tests.unit.test_media_aggregate tests.unit.test_system_apps_notes tests.unit.test_app_baseline_login_order \
  tests.unit.test_selinux_journal_senders tests.unit.test_fingerprint_sign_in tests.unit.test_pi_override_weak_deps tests.unit.test_person_session_exemptions
python3 -B tools/check-devices.py
python3 -B tools/i18n/check_strings.py
python3 -B -m unittest tests.unit.test_i18n_check_strings
python3 -B -m unittest tests.unit.test_device_tree tests.unit.test_device_kit tests.unit.test_device_kernels
python3 -B -m unittest discover -s tests/os -p test_media_vm_iso.py
python3 -B -m unittest discover -s tests/os -p test_ostree_pkglist.py
python3 -B -m unittest discover -s tests/os -p test_prepared_export.py
