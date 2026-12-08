#!/usr/bin/env bash
# rpm2cpio must not feed a pipe in shell scripts. cpio stops reading at the archive trailer while rpm2cpio
# still writes padding, so under pipefail the producer can die of SIGPIPE (exit 141) and fail the pipeline.
# Either write the payload to a file first, or tolerate only that status:
#   { rpm2cpio "$rpm" || [ $? -eq 141 ]; } | cpio -idm --quiet
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
# Left out: scripts whose package check cannot build on main as it stands (luma-handheld, luma-relay,
# wine-relay-integration), and scripts of released packages (kernel-luma-rpi, viola-browser-stable), where
# a release would force a kernel/browser rebuild. They take the guard with their next release.
bad=$(git grep -nE 'rpm2cpio' -- '*.sh' ':!tools/check-rpm2cpio-pipe.sh' \
  ':!scripts/packages/build-kernel-luma-rpi.sh' \
  ':!src/external/viola/chromium-linux/luma-package/assemble-native-engine.sh' \
  ':!scripts/packages/build-luma-handheld.sh' ':!scripts/packages/build-luma-relay.sh' \
  ':!scripts/packages/build-wine-relay-integration.sh' |
  grep -vE '^[^:]+:[0-9]+:[[:space:]]*#' |
  sed -E 's/\|\| \[ \$\? -eq 141 \]; \} *[|]//' |
  grep -E 'rpm2cpio[^|]*[|]([^|]|$)' || true)
if [ -n "$bad" ]; then
  printf 'rpm2cpio piped without the SIGPIPE guard (see tools/check-rpm2cpio-pipe.sh):\n%s\n' "$bad" >&2
  exit 1
fi
