#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# greenboot restarts the phone right after these scripts. The phone can already be in use by then: hold the restart
# back while a call runs, and for 15 minutes after an emergency call. The guard limits by itself how long a service
# that doesn't answer counts as a call, so a broken update is still rolled back.
guard=${LUMA_CALL_GUARD:-/usr/libexec/luma-call-guard}
[ ! -x "$guard" ] || "$guard" wait || :
exit 0
