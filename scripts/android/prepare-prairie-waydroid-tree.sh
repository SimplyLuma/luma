#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Maintain a clean, committed Android source state for incremental Prairie
# windowing builds. Waydroid's official patch driver and the Prairie deltas are
# applied once, recorded by exact hashes, and left in place between builds.
# The canonical builder calls --reset before a clean release build.

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck source=/dev/null
source "$repo_root/config/android/waydroid-source.env"

source_root=${LUMA_WAYDROID_SOURCE_ROOT:-$repo_root/build/android/lineage-20}
state_file="$source_root/.repo/luma-prairie-windowing-state"
waydroid_patch_script="$source_root/vendor/extra/waydroid-patches/apply-patches.sh"
hardware_root="$source_root/hardware/waydroid"
lineage_root="$source_root/lineage-sdk"
framework_root="$source_root/frameworks/base"
native_root="$source_root/frameworks/native"
device_root="$source_root/device/waydroid/waydroid"
jelly_root="$source_root/packages/apps/Jelly"
jelly_patch="$repo_root/patches/android-jelly/0001-luma-consume-handled-app-redirects.patch"
vendor_extra_root="$source_root/vendor/extra"
vendor_extra_patch="$repo_root/patches/android-vendor-extra/0001-luma-idempotent-pc-feature-mask.patch"
libhidl_root="$source_root/system/libhidl"
libhidl_patch="$repo_root/patches/android-system-libhidl/0001-luma-copy-service-manager-under-lock.patch"
mesa_build_patch="$repo_root/patches/android-mesa/0001-bound-nested-build-jobs.patch"
mesa_android_patch="$repo_root/patches/android-mesa/0002-waydroid-android-formats.patch"
mesa_gbm_patch="$repo_root/patches/android-mesa/0003-gbm-serialize-shared-context-maps.patch"
mesa_astc_patch="$repo_root/patches/android-mesa/0004-panfrost-astc-unorm8-decode-is-ldr.patch"
minigbm_yv12_patch="$repo_root/patches/android-minigbm/0001-gbm-mesa-describe-yv12-planes.patch"
soong_gc_patch="$repo_root/patches/android-soong/0001-pass-build-host-go-gc-budget.patch"
soong_cpu_patch="$repo_root/patches/android-soong/0002-pass-build-host-go-parallel-budget.patch"
blueprint_cpu_patch="$repo_root/patches/android-blueprint/0001-honor-host-go-concurrency.patch"
make_host_patch="$repo_root/patches/android-make/0001-luma-native-image-host-tools.patch"
property_admission_patch="$repo_root/patches/android-system-core/0001-luma-property-writer-admission.patch"
hardware_patch="$repo_root/patches/android-hardware-waydroid/0001-prairie-native-android-window-chrome.patch"
hardware_pointer_patch="$repo_root/patches/android-hardware-waydroid/0002-prairie-host-pointer-policy.patch"
hardware_frame_patch="$repo_root/patches/android-hardware-waydroid/0003-luma-appkit-content-island.patch"
hardware_treatment_patch="$repo_root/patches/android-hardware-waydroid/0004-luma-surface-treatment-frame.patch"
hardware_lumaui_frame_patch="$repo_root/patches/android-hardware-waydroid/0007-lumaui-current-inset-frame.patch"
hardware_window_behavior_patch="$repo_root/patches/android-hardware-waydroid/0008-luma-desktop-window-behavior-recovery.patch"
hardware_chrome_ownership_patch="$repo_root/patches/android-hardware-waydroid/0009-luma-frame-buffer-thread-ownership.patch"
hardware_task_lifetime_patch="$repo_root/patches/android-hardware-waydroid/0010-luma-authoritative-task-removal.patch"
hardware_initial_resize_patch="$repo_root/patches/android-hardware-waydroid/0011-luma-mandatory-initial-task-resize.patch"
hardware_rpc_threadpool_patch="$repo_root/patches/android-hardware-waydroid/0012-luma-shared-composer-rpc-threadpool.patch"
hardware_buffer_bounds_patch="$repo_root/patches/android-hardware-waydroid/0013-luma-software-buffer-allocation-bounds.patch"
hardware_configure_lock_patch="$repo_root/patches/android-hardware-waydroid/0014-luma-configure-invalidation-lock-order.patch"
hardware_native_clipboard_patch="$repo_root/patches/android-hardware-waydroid/0015-luma-native-clipboard-caller-admission.patch"
hardware_clipboard_transfer_patch="$repo_root/patches/android-hardware-waydroid/0016-luma-bounded-native-clipboard-transfer.patch"
hardware_task_admission_patch="$repo_root/patches/android-hardware-waydroid/0017-luma-native-task-caller-admission.patch"
hardware_task_channel_patch="$repo_root/patches/android-hardware-waydroid/0018-luma-bound-task-channel-io.patch"
hardware_app_settings_patch="$repo_root/patches/android-hardware-waydroid/0019-luma-native-app-settings-action.patch"
hardware_desktop_canvas_patch="$repo_root/patches/android-hardware-waydroid/0020-luma-logical-desktop-canvas.patch"
hardware_handheld_fill_patch="$repo_root/patches/android-hardware-waydroid/0021-luma-handheld-task-window-fill.patch"
hardware_text_input_patch="$repo_root/patches/android-hardware-waydroid/0022-luma-host-text-input.patch"
hardware_video_layer_patch="$repo_root/patches/android-hardware-waydroid/0023-luma-video-layer-conversion.patch"
hardware_touch_density_patch="$repo_root/patches/android-hardware-waydroid/0024-luma-touch-presentation-density.patch"
hardware_task_calls_patch="$repo_root/patches/android-hardware-waydroid/0025-luma-task-calls-without-locks.patch"
hardware_frame_pace_patch="$repo_root/patches/android-hardware-waydroid/0026-luma-pace-frames-to-the-compositor.patch"
hardware_colour_order_patch="$repo_root/patches/android-hardware-waydroid/0027-luma-send-android-colour-order.patch"
hardware_follow_screen_patch="$repo_root/patches/android-hardware-waydroid/0028-luma-follow-the-built-in-screen.patch"
lineage_task_lifetime_patch="$repo_root/patches/android-lineage-sdk/0001-luma-authoritative-task-removal.patch"
lineage_notification_patch="$repo_root/patches/android-lineage-sdk/0002-luma-notification-lifecycle.patch"
lineage_admission_patch="$repo_root/patches/android-lineage-sdk/0003-luma-platform-caller-admission.patch"
lineage_clipboard_patch="$repo_root/patches/android-lineage-sdk/0004-luma-native-clipboard-reconnect.patch"
lineage_reply_patch="$repo_root/patches/android-lineage-sdk/0005-luma-native-notification-replies.patch"
lineage_icon_patch="$repo_root/patches/android-lineage-sdk/0006-luma-unmasked-adaptive-icons.patch"
lineage_bridge_patch="$repo_root/patches/android-lineage-sdk/0007-luma-host-bridge-refusals-stay-local.patch"
framework_patch="$repo_root/patches/android-frameworks-base/0001-prairie-host-owned-window-chrome.patch"
framework_status_bar_patch="$repo_root/patches/android-frameworks-base/0002-luma-host-status-bar-inset.patch"
framework_orientation_patch="$repo_root/patches/android-frameworks-base/0003-luma-handheld-app-orientation.patch"
device_patch="$repo_root/patches/android-device-waydroid/0001-prairie-host-window-product-property.patch"
device_codec_patch="$repo_root/patches/android-device-waydroid/0002-luma-codec-services-match-the-image.patch"
device_input_method_patch="$repo_root/patches/android-device-waydroid/0003-luma-input-method.patch"
device_forced_density_patch="$repo_root/patches/android-device-waydroid/0004-luma-forced-display-density.patch"
device_microg_patch="$repo_root/patches/android-device-waydroid/0005-luma-microg.patch"
device_task_profiles_patch="$repo_root/patches/android-device-waydroid/0006-luma-cgroup-v2-task-profiles.patch"
native_patch="$repo_root/patches/android-frameworks-native/0001-luma-task-layer-ownership.patch"
native_density_patch="$repo_root/patches/android-frameworks-native/0002-luma-read-display-density-when-queried.patch"

test -d "$source_root/.repo" || {
  printf 'error: synchronize the pinned Android source first\n' >&2
  exit 1
}
test -x "$waydroid_patch_script"

# The pinned WebView and Mesa projects contain LFS working files. Without the
# filter a clean checkout appears dirty, after a costly full-tree scan.
command -v git-lfs >/dev/null || {
  printf 'error: Git LFS is required for the pinned Android source; install git-lfs and run git lfs install\n' >&2
  exit 1
}
git -C "$source_root" config --get filter.lfs.process >/dev/null || {
  printf 'error: configure the Android builder Git LFS filter with git lfs install before preparing source\n' >&2
  exit 1
}

tree_snapshot() {
  (
    cd "$source_root"
    repo forall -c 'printf "%s %s\n" "$REPO_PATH" "$(git rev-parse HEAD)"'
  ) | sort | sha256sum | awk '{print $1}'
}

dirty_projects() {
  local verify_jobs=${LUMA_ANDROID_VERIFY_JOBS:-2}
  case "$verify_jobs" in
    1|2|3|4|5|6|7|8) ;;
    *) printf 'error: LUMA_ANDROID_VERIFY_JOBS must be 1..8\n' >&2; return 2 ;;
  esac
  (
    cd "$source_root"
    printf 'Checking Android source projects (verification jobs=%s)...\n' "$verify_jobs" >&2
    # Parallel Git index preloads contend on compressed source filesystems.
    # This changes scheduling only: retain tracked and untracked file checks.
    repo forall -j "$verify_jobs" -e -c '
      status=$(git -c core.preloadIndex=false status --porcelain) || {
        printf "error: cannot inspect Android project %s\n" "$REPO_PATH" >&2
        exit 2
      }
      test -z "$status" || printf "%s\n" "$REPO_PATH"
    ' || return 2
    printf 'Android source project checks completed.\n' >&2
  )
}

tree_is_clean() {
  local dirty
  # A failed Git/repo command must not become an empty, apparently clean tree.
  dirty=$(dirty_projects) || return 2
  test -z "$dirty"
}

official_input_sha() {
  {
    printf '%s\n' \
      "$LUMA_WAYDROID_LINEAGE_BRANCH" \
      "$LUMA_WAYDROID_VENDOR_REVISION" \
      "$LUMA_WAYDROID_HARDWARE_REVISION" \
      "$LUMA_ANDROID_FRAMEWORKS_BASE_REVISION" \
      "$LUMA_WAYDROID_DEVICE_REVISION"
    git -C "$source_root/vendor/extra" ls-tree -r HEAD waydroid-patches
  } | sha256sum | awk '{print $1}'
}

patch_sha() {
  sha256sum "$1" | awk '{print $1}'
}

write_state() {
  local temporary
  temporary=$(mktemp "$state_file.XXXXXX")
  {
    printf 'STATE_VERSION=1\n'
    printf 'OFFICIAL_INPUT_SHA=%s\n' "$(official_input_sha)"
    printf 'TREE_SNAPSHOT=%s\n' "$(tree_snapshot)"
    printf 'HARDWARE_OFFICIAL_HEAD=%s\n' "$hardware_official_head"
    printf 'LINEAGE_OFFICIAL_HEAD=%s\n' "$lineage_official_head"
    printf 'LINEAGE_TASK_LIFETIME_PATCH_SHA=%s\n' "$(patch_sha "$lineage_task_lifetime_patch")"
    printf 'LINEAGE_NOTIFICATION_PATCH_SHA=%s\n' "$(patch_sha "$lineage_notification_patch")"
    printf 'LINEAGE_ADMISSION_PATCH_SHA=%s\n' "$(patch_sha "$lineage_admission_patch")"
    printf 'LINEAGE_CLIPBOARD_PATCH_SHA=%s\n' "$(patch_sha "$lineage_clipboard_patch")"
    printf 'LINEAGE_REPLY_PATCH_SHA=%s\n' "$(patch_sha "$lineage_reply_patch")"
    printf 'LINEAGE_ICON_PATCH_SHA=%s\n' "$(patch_sha "$lineage_icon_patch")"
    printf 'LINEAGE_BRIDGE_PATCH_SHA=%s\n' "$(patch_sha "$lineage_bridge_patch")"
    printf 'HARDWARE_TASK_LIFETIME_PATCH_SHA=%s\n' "$(patch_sha "$hardware_task_lifetime_patch")"
    printf 'HARDWARE_INITIAL_RESIZE_PATCH_SHA=%s\n' "$(patch_sha "$hardware_initial_resize_patch")"
    printf 'HARDWARE_RPC_THREADPOOL_PATCH_SHA=%s\n' "$(patch_sha "$hardware_rpc_threadpool_patch")"
    printf 'HARDWARE_BUFFER_BOUNDS_PATCH_SHA=%s\n' "$(patch_sha "$hardware_buffer_bounds_patch")"
    printf 'HARDWARE_CONFIGURE_LOCK_PATCH_SHA=%s\n' "$(patch_sha "$hardware_configure_lock_patch")"
    printf 'HARDWARE_NATIVE_CLIPBOARD_PATCH_SHA=%s\n' "$(patch_sha "$hardware_native_clipboard_patch")"
    printf 'HARDWARE_CLIPBOARD_TRANSFER_PATCH_SHA=%s\n' "$(patch_sha "$hardware_clipboard_transfer_patch")"
    printf 'HARDWARE_TASK_ADMISSION_PATCH_SHA=%s\n' "$(patch_sha "$hardware_task_admission_patch")"
    printf 'HARDWARE_TASK_CHANNEL_PATCH_SHA=%s\n' "$(patch_sha "$hardware_task_channel_patch")"
    printf 'HARDWARE_APP_SETTINGS_PATCH_SHA=%s\n' "$(patch_sha "$hardware_app_settings_patch")"
    printf 'HARDWARE_DESKTOP_CANVAS_PATCH_SHA=%s\n' "$(patch_sha "$hardware_desktop_canvas_patch")"
    printf 'HARDWARE_HANDHELD_FILL_PATCH_SHA=%s\n' "$(patch_sha "$hardware_handheld_fill_patch")"
    printf 'HARDWARE_TEXT_INPUT_PATCH_SHA=%s\n' "$(patch_sha "$hardware_text_input_patch")"
    printf 'HARDWARE_VIDEO_LAYER_PATCH_SHA=%s\n' "$(patch_sha "$hardware_video_layer_patch")"
    printf 'HARDWARE_TOUCH_DENSITY_PATCH_SHA=%s\n' "$(patch_sha "$hardware_touch_density_patch")"
    printf 'HARDWARE_TASK_CALLS_PATCH_SHA=%s\n' "$(patch_sha "$hardware_task_calls_patch")"
    printf 'HARDWARE_FRAME_PACE_PATCH_SHA=%s\n' "$(patch_sha "$hardware_frame_pace_patch")"
    printf 'HARDWARE_COLOUR_ORDER_PATCH_SHA=%s\n' "$(patch_sha "$hardware_colour_order_patch")"
    printf 'HARDWARE_FOLLOW_SCREEN_PATCH_SHA=%s\n' "$(patch_sha "$hardware_follow_screen_patch")"
    printf 'FRAMEWORK_OFFICIAL_HEAD=%s\n' "$framework_official_head"
    printf 'NATIVE_OFFICIAL_HEAD=%s\n' "$native_official_head"
    printf 'NATIVE_PATCH_SHA=%s\n' "$(patch_sha "$native_patch")"
    printf 'NATIVE_DENSITY_PATCH_SHA=%s\n' "$(patch_sha "$native_density_patch")"
    printf 'DEVICE_OFFICIAL_HEAD=%s\n' "$device_official_head"
    printf 'JELLY_OFFICIAL_HEAD=%s\n' "$jelly_official_head"
    printf 'JELLY_PATCH_SHA=%s\n' "$(patch_sha "$jelly_patch")"
    printf 'HARDWARE_PATCH_SHA=%s\n' "$(patch_sha "$hardware_patch")"
    printf 'HARDWARE_POINTER_PATCH_SHA=%s\n' "$(patch_sha "$hardware_pointer_patch")"
    printf 'HARDWARE_FRAME_PATCH_SHA=%s\n' "$(patch_sha "$hardware_frame_patch")"
    printf 'HARDWARE_TREATMENT_PATCH_SHA=%s\n' "$(patch_sha "$hardware_treatment_patch")"
    printf 'HARDWARE_CHROME_OWNERSHIP_PATCH_SHA=%s\n' "$(patch_sha "$hardware_chrome_ownership_patch")"
    printf 'HARDWARE_WINDOW_BEHAVIOR_PATCH_SHA=%s\n' "$(patch_sha "$hardware_window_behavior_patch")"
    printf 'HARDWARE_LUMAUI_FRAME_PATCH_SHA=%s\n' "$(patch_sha "$hardware_lumaui_frame_patch")"
    printf 'ALLOCATOR_PATCH_SHA=%s\n' "$(patch_sha "$repo_root/patches/android-hardware-libhardware/0001-luma-software-yuv-buffers.patch")"
    printf 'MESA_BUILD_PATCH_SHA=%s\n' "$(patch_sha "$mesa_build_patch")"
    printf 'MESA_ANDROID_PATCH_SHA=%s\n' "$(patch_sha "$mesa_android_patch")"
    printf 'MESA_GBM_PATCH_SHA=%s\n' "$(patch_sha "$mesa_gbm_patch")"
    printf 'MESA_ASTC_PATCH_SHA=%s\n' "$(patch_sha "$mesa_astc_patch")"
    printf 'MINIGBM_YV12_PATCH_SHA=%s\n' "$(patch_sha "$minigbm_yv12_patch")"
    printf 'PROPERTY_ADMISSION_PATCH_SHA=%s\n' "$(patch_sha "$property_admission_patch")"
    printf 'SOONG_GC_PATCH_SHA=%s\n' "$(patch_sha "$soong_gc_patch")"
    printf 'SOONG_CPU_PATCH_SHA=%s\n' "$(patch_sha "$soong_cpu_patch")"
    printf 'BLUEPRINT_CPU_PATCH_SHA=%s\n' "$(patch_sha "$blueprint_cpu_patch")"
    printf 'MAKE_HOST_PATCH_SHA=%s\n' "$(patch_sha "$make_host_patch")"
    printf 'FRAMEWORK_PATCH_SHA=%s\n' "$(patch_sha "$framework_patch")"
    printf 'FRAMEWORK_STATUS_BAR_PATCH_SHA=%s\n' "$(patch_sha "$framework_status_bar_patch")"
    printf 'FRAMEWORK_ORIENTATION_PATCH_SHA=%s\n' "$(patch_sha "$framework_orientation_patch")"
    printf 'VENDOR_EXTRA_OFFICIAL_HEAD=%s\n' "$vendor_extra_official_head"
    printf 'VENDOR_EXTRA_PATCH_SHA=%s\n' "$(patch_sha "$vendor_extra_patch")"
    printf 'LIBHIDL_OFFICIAL_HEAD=%s\n' "$libhidl_official_head"
    printf 'LIBHIDL_PATCH_SHA=%s\n' "$(patch_sha "$libhidl_patch")"
    printf 'DEVICE_PATCH_SHA=%s\n' "$(patch_sha "$device_patch")"
    printf 'DEVICE_CODEC_PATCH_SHA=%s\n' "$(patch_sha "$device_codec_patch")"
    printf 'DEVICE_INPUT_METHOD_PATCH_SHA=%s\n' "$(patch_sha "$device_input_method_patch")"
    printf 'DEVICE_FORCED_DENSITY_PATCH_SHA=%s\n' "$(patch_sha "$device_forced_density_patch")"
    printf 'DEVICE_MICROG_PATCH_SHA=%s\n' "$(patch_sha "$device_microg_patch")"
    printf 'DEVICE_TASK_PROFILES_PATCH_SHA=%s\n' "$(patch_sha "$device_task_profiles_patch")"
  } >"$temporary"
  mv "$temporary" "$state_file"
}

commit_patch() {
  local project=$1 message=$2
  git -C "$project" add -A
  GIT_AUTHOR_NAME='Project Luma Build' \
    GIT_AUTHOR_EMAIL='build@projectluma.invalid' \
    GIT_COMMITTER_NAME='Project Luma Build' \
    GIT_COMMITTER_EMAIL='build@projectluma.invalid' \
    git -C "$project" commit -q -m "$message"
}

reset_prepared_tree() {
  if [ ! -f "$state_file" ]; then
    tree_is_clean || {
      printf 'error: refusing to reset an untracked dirty Android tree\n' >&2
      exit 1
    }
    return
  fi
  # shellcheck source=/dev/null
  source "$state_file"
  [ "${STATE_VERSION:-}" = 1 ]
  [ "$(tree_snapshot)" = "${TREE_SNAPSHOT:-}" ] || {
    printf 'error: prepared Android tree drifted; refusing automatic reset\n' >&2
    exit 1
  }
  tree_is_clean || {
    printf 'error: prepared Android tree has uncommitted changes\n' >&2
    exit 1
  }
  (
    cd "$source_root"
    repo forall -c 'git reset --hard -q "$REPO_LREV"; git clean -fdq'
  )
  rm -f "$state_file"
  printf 'Prairie Waydroid source returned to the pinned clean manifest\n'
}

if [ "${1:-}" = --reset ]; then
  [ "$#" -eq 1 ] || exit 2
  reset_prepared_tree
  exit 0
fi
[ "$#" -eq 0 ] || {
  printf 'usage: %s [--reset]\n' "$0" >&2
  exit 2
}

if [ ! -f "$state_file" ]; then
  tree_is_clean || {
    printf 'error: Android source tree has uncommitted changes\n' >&2
    exit 1
  }
  test "$(git -C "$hardware_root" rev-parse HEAD)" = \
    "$LUMA_WAYDROID_HARDWARE_REVISION"
  test "$(git -C "$framework_root" rev-parse HEAD)" = \
    "$LUMA_ANDROID_FRAMEWORKS_BASE_REVISION"
  test "$(git -C "$device_root" rev-parse HEAD)" = \
    "$LUMA_WAYDROID_DEVICE_REVISION"

  (
    cd "$source_root"
    GIT_COMMITTER_NAME='Project Luma Build' \
      GIT_COMMITTER_EMAIL='build@projectluma.invalid' \
      TERM=${TERM:-xterm} \
      bash "$waydroid_patch_script"
  )
  hardware_official_head=$(git -C "$hardware_root" rev-parse HEAD)
  lineage_official_head=$(git -C "$lineage_root" rev-parse HEAD)
  framework_official_head=$(git -C "$framework_root" rev-parse HEAD)
  native_official_head=$(git -C "$native_root" rev-parse HEAD)
  device_official_head=$(git -C "$device_root" rev-parse HEAD)
  jelly_official_head=$(git -C "$jelly_root" rev-parse HEAD)
  vendor_extra_official_head=$(git -C "$vendor_extra_root" rev-parse HEAD)
  libhidl_official_head=$(git -C "$libhidl_root" rev-parse HEAD)

  git -C "$hardware_root" apply --binary "$hardware_patch"
  git -C "$hardware_root" apply "$hardware_pointer_patch"
  git -C "$hardware_root" apply "$hardware_frame_patch"
  git -C "$hardware_root" apply "$hardware_treatment_patch"
  git -C "$hardware_root" apply "$hardware_lumaui_frame_patch"
  git -C "$hardware_root" apply "$hardware_window_behavior_patch"
  git -C "$hardware_root" apply "$hardware_chrome_ownership_patch"
  git -C "$hardware_root" apply "$hardware_task_lifetime_patch"
  git -C "$hardware_root" apply "$hardware_initial_resize_patch"
  git -C "$hardware_root" apply "$hardware_rpc_threadpool_patch"
  git -C "$hardware_root" apply "$hardware_buffer_bounds_patch"
  git -C "$hardware_root" apply "$hardware_configure_lock_patch"
  git -C "$hardware_root" apply "$hardware_native_clipboard_patch"
  git -C "$hardware_root" apply "$hardware_clipboard_transfer_patch"
  git -C "$hardware_root" apply "$hardware_task_admission_patch"
  git -C "$hardware_root" apply "$hardware_task_channel_patch"
  git -C "$hardware_root" apply "$hardware_app_settings_patch"
  git -C "$hardware_root" apply "$hardware_desktop_canvas_patch"
  git -C "$hardware_root" apply "$hardware_handheld_fill_patch"
  git -C "$hardware_root" apply --binary "$hardware_text_input_patch"
  git -C "$hardware_root" apply "$hardware_video_layer_patch"
  git -C "$hardware_root" apply "$hardware_touch_density_patch"
  git -C "$hardware_root" apply "$hardware_task_calls_patch"
  git -C "$hardware_root" apply "$hardware_frame_pace_patch"
  git -C "$hardware_root" apply "$hardware_colour_order_patch"
  git -C "$hardware_root" apply "$hardware_follow_screen_patch"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-clipboard-transfer.h" "$hardware_root/hwcomposer/luma-clipboard-transfer.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-rgb-copy-bounds.h" "$hardware_root/hwcomposer/luma-rgb-copy-bounds.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-task-lifetime.h" "$hardware_root/hwcomposer/luma-task-lifetime.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-task-calls.h" "$hardware_root/hwcomposer/luma-task-calls.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-window-callbacks.h" "$hardware_root/hwcomposer/luma-window-callbacks.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-task-resize.h" "$hardware_root/hwcomposer/luma-task-resize.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-app-settings-channel.h" "$hardware_root/hwcomposer/luma-app-settings-channel.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-desktop-canvas.h" "$hardware_root/hwcomposer/luma-desktop-canvas.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/Figtree-OFL.txt" "$hardware_root/hwcomposer/fonts/OFL.txt"
  for header in luma-window-frame.h luma-frame-tokens.h luma-frame-glyphs.h; do
    cmp "$repo_root/src/luma-platform/compat/$header" "$hardware_root/hwcomposer/$header"
  done
  commit_patch "$hardware_root" 'Prairie native Android window chrome'
  git -C "$lineage_root" apply "$lineage_task_lifetime_patch"
  git -C "$lineage_root" apply "$lineage_notification_patch"
  git -C "$lineage_root" apply "$lineage_admission_patch"
  git -C "$lineage_root" apply "$lineage_clipboard_patch"
  git -C "$lineage_root" apply "$lineage_reply_patch"
  git -C "$lineage_root" apply "$lineage_icon_patch"
  git -C "$lineage_root" apply "$lineage_bridge_patch"
  cmp "$repo_root/patches/android-lineage-sdk/java/HostCallerPolicy.java" \
    "$lineage_root/lineage/lib/main/java/org/lineageos/platform/internal/HostCallerPolicy.java"
  cmp "$repo_root/patches/android-lineage-sdk/java/NotificationReplyDispatcher.java" \
    "$lineage_root/lineage/lib/main/java/org/lineageos/platform/internal/NotificationReplyDispatcher.java"
  commit_patch "$lineage_root" 'Luma authoritative Android task removal'
  git -C "$framework_root" apply "$framework_patch"
  git -C "$framework_root" apply "$framework_status_bar_patch"
  git -C "$framework_root" apply "$framework_orientation_patch"
  commit_patch "$framework_root" 'Prairie host-owned Android window chrome'
  git -C "$native_root" apply "$native_patch"
  commit_patch "$native_root" 'Luma inherited Android task layer ownership'
  git -C "$native_root" apply "$native_density_patch"
  commit_patch "$native_root" 'Luma reads the display density when queried'
  git -C "$device_root" apply "$device_patch"
  git -C "$device_root" apply "$device_codec_patch"
  git -C "$device_root" apply "$device_input_method_patch"
  git -C "$device_root" apply "$device_forced_density_patch"
  git -C "$device_root" apply "$device_microg_patch"
  git -C "$device_root" apply "$device_task_profiles_patch"
  commit_patch "$device_root" 'Prairie Android product window policy'
  git -C "$jelly_root" apply "$jelly_patch"
  commit_patch "$jelly_root" 'Consume browser navigation after successful app redirect'
  git -C "$vendor_extra_root" apply "$vendor_extra_patch"
  commit_patch "$vendor_extra_root" 'Bound Android PC feature mount to one per boot'
  git -C "$libhidl_root" apply "$libhidl_patch"
  commit_patch "$libhidl_root" 'Retain HIDL manager strong reference under lock'
  python3 "$repo_root/scripts/android/integrate-software-gralloc.py" "$source_root"
  commit_patch "$source_root/hardware/libhardware" 'Luma software-YUV allocator'
  git -C "$source_root/external/mesa" apply "$mesa_build_patch"
  commit_patch "$source_root/external/mesa" 'Bound nested Mesa jobs to the admitted build budget'
  git -C "$source_root/external/mesa" apply "$mesa_android_patch"
  commit_patch "$source_root/external/mesa" 'Waydroid Android formats and aarch64 radeonsi GTT'
  git -C "$source_root/external/mesa" apply "$mesa_gbm_patch"
  commit_patch "$source_root/external/mesa" 'Serialize gbm maps on the shared context'
  git -C "$source_root/external/mesa" apply "$mesa_astc_patch"
  commit_patch "$source_root/external/mesa" 'panfrost: decode ASTC as LDR for UNORM8 precision'
  git -C "$source_root/external/minigbm" apply "$minigbm_yv12_patch"
  commit_patch "$source_root/external/minigbm" 'Describe gbm_mesa YV12 buffers as three planes'
  git -C "$source_root/build/soong" apply "$soong_gc_patch"
  commit_patch "$source_root/build/soong" 'Preserve explicit host Go GC tuning in the isolated compiler'
  git -C "$source_root/build/soong" apply "$soong_cpu_patch"
  commit_patch "$source_root/build/soong" 'Preserve explicit host Go scheduler concurrency'
  git -C "$source_root/build/blueprint" apply "$blueprint_cpu_patch"
  commit_patch "$source_root/build/blueprint" 'Honor explicit host Go scheduler concurrency'
  git -C "$source_root/build/make" apply "$make_host_patch"
  commit_patch "$source_root/build/make" 'Scope Luma images to native build host tools'
  git -C "$source_root/system/core" apply "$property_admission_patch"
  commit_patch "$source_root/system/core" 'Reject Android application property writers'
  write_state
  printf 'Prairie Waydroid incremental source prepared\n'
  exit 0
fi

# shellcheck source=/dev/null
source "$state_file"
[ "${STATE_VERSION:-}" = 1 ]
[ "$(official_input_sha)" = "${OFFICIAL_INPUT_SHA:-}" ] || {
  printf 'error: pinned Waydroid inputs changed; run a clean release build first\n' >&2
  exit 1
}
[ "$(tree_snapshot)" = "${TREE_SNAPSHOT:-}" ] || {
  printf 'error: prepared Android tree commit state drifted\n' >&2
  exit 1
}
tree_is_clean || {
  printf 'error: prepared Android tree has uncommitted changes\n' >&2
  exit 1
}

hardware_official_head=$HARDWARE_OFFICIAL_HEAD
lineage_official_head=${LINEAGE_OFFICIAL_HEAD:-$(git -C "$lineage_root" rev-parse HEAD)}
framework_official_head=$FRAMEWORK_OFFICIAL_HEAD
native_official_head=${NATIVE_OFFICIAL_HEAD:-$(git -C "$native_root" rev-parse HEAD)}
device_official_head=$DEVICE_OFFICIAL_HEAD
jelly_official_head=${JELLY_OFFICIAL_HEAD:-$(git -C "$jelly_root" rev-parse HEAD)}
vendor_extra_official_head=${VENDOR_EXTRA_OFFICIAL_HEAD:-$(git -C "$vendor_extra_root" rev-parse HEAD)}
libhidl_official_head=${LIBHIDL_OFFICIAL_HEAD:-$(git -C "$libhidl_root" rev-parse HEAD)}

changed=0
if [ -n "${MAKE_HOST_PATCH_SHA:-}" ] && [ "$(patch_sha "$make_host_patch")" != "$MAKE_HOST_PATCH_SHA" ]; then
  printf 'error: image host policy changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${MAKE_HOST_PATCH_SHA:-}" ]; then
  git -C "$source_root/build/make" apply "$make_host_patch"
  commit_patch "$source_root/build/make" 'Scope Luma images to native build host tools'
  changed=1
fi
if [ -n "${BLUEPRINT_CPU_PATCH_SHA:-}" ] && [ "$(patch_sha "$blueprint_cpu_patch")" != "$BLUEPRINT_CPU_PATCH_SHA" ]; then
  printf 'error: Blueprint CPU policy changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${BLUEPRINT_CPU_PATCH_SHA:-}" ]; then
  git -C "$source_root/build/blueprint" apply "$blueprint_cpu_patch"
  commit_patch "$source_root/build/blueprint" 'Honor explicit host Go scheduler concurrency'
  changed=1
fi
if [ -n "${PROPERTY_ADMISSION_PATCH_SHA:-}" ] && [ "$(patch_sha "$property_admission_patch")" != "$PROPERTY_ADMISSION_PATCH_SHA" ]; then
  printf 'error: property admission changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${PROPERTY_ADMISSION_PATCH_SHA:-}" ]; then
  git -C "$source_root/system/core" apply "$property_admission_patch"
  commit_patch "$source_root/system/core" 'Reject Android application property writers'
  changed=1
fi
if [ -n "${SOONG_GC_PATCH_SHA:-}" ] && [ "$(patch_sha "$soong_gc_patch")" != "$SOONG_GC_PATCH_SHA" ]; then
  printf 'error: Soong compiler policy changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${SOONG_GC_PATCH_SHA:-}" ]; then
  git -C "$source_root/build/soong" apply "$soong_gc_patch"
  commit_patch "$source_root/build/soong" 'Preserve explicit host Go GC tuning in the isolated compiler'
  changed=1
fi
if [ -n "${SOONG_CPU_PATCH_SHA:-}" ] && [ "$(patch_sha "$soong_cpu_patch")" != "$SOONG_CPU_PATCH_SHA" ]; then
  printf 'error: Soong CPU policy changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${SOONG_CPU_PATCH_SHA:-}" ]; then
  git -C "$source_root/build/soong" apply "$soong_cpu_patch"
  commit_patch "$source_root/build/soong" 'Preserve explicit host Go scheduler concurrency'
  changed=1
fi
if [ "$(patch_sha "$native_patch")" != "${NATIVE_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$native_density_patch")" != "${NATIVE_DENSITY_PATCH_SHA:-}" ]; then
  if [ -n "${NATIVE_PATCH_SHA:-}" ]; then
    git -C "$native_root" reset --hard -q "$native_official_head"
    git -C "$native_root" clean -fdq
  fi
  git -C "$native_root" apply "$native_patch"
  commit_patch "$native_root" 'Luma inherited Android task layer ownership'
  git -C "$native_root" apply "$native_density_patch"
  commit_patch "$native_root" 'Luma reads the display density when queried'
  changed=1
fi
if [ -n "${MESA_BUILD_PATCH_SHA:-}" ] && [ "$(patch_sha "$mesa_build_patch")" != "$MESA_BUILD_PATCH_SHA" ]; then
  printf 'error: Mesa build policy changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${MESA_BUILD_PATCH_SHA:-}" ]; then
  git -C "$source_root/external/mesa" apply "$mesa_build_patch"
  commit_patch "$source_root/external/mesa" 'Bound nested Mesa jobs to the admitted build budget'
  changed=1
fi
if [ -n "${MESA_ANDROID_PATCH_SHA:-}" ] && [ "$(patch_sha "$mesa_android_patch")" != "$MESA_ANDROID_PATCH_SHA" ]; then
  printf 'error: Mesa Android delta changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${MESA_ANDROID_PATCH_SHA:-}" ]; then
  git -C "$source_root/external/mesa" apply "$mesa_android_patch"
  commit_patch "$source_root/external/mesa" 'Waydroid Android formats and aarch64 radeonsi GTT'
  changed=1
fi
if [ -n "${MESA_GBM_PATCH_SHA:-}" ] && [ "$(patch_sha "$mesa_gbm_patch")" != "$MESA_GBM_PATCH_SHA" ]; then
  printf 'error: Mesa gbm patch changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${MESA_GBM_PATCH_SHA:-}" ]; then
  git -C "$source_root/external/mesa" apply "$mesa_gbm_patch"
  commit_patch "$source_root/external/mesa" 'Serialize gbm maps on the shared context'
  changed=1
fi
if [ -n "${MESA_ASTC_PATCH_SHA:-}" ] && [ "$(patch_sha "$mesa_astc_patch")" != "$MESA_ASTC_PATCH_SHA" ]; then
  printf 'error: Mesa ASTC patch changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${MESA_ASTC_PATCH_SHA:-}" ]; then
  git -C "$source_root/external/mesa" apply "$mesa_astc_patch"
  commit_patch "$source_root/external/mesa" 'panfrost: decode ASTC as LDR for UNORM8 precision'
  changed=1
fi
if [ -n "${MINIGBM_YV12_PATCH_SHA:-}" ] && [ "$(patch_sha "$minigbm_yv12_patch")" != "$MINIGBM_YV12_PATCH_SHA" ]; then
  printf 'error: minigbm YV12 patch changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${MINIGBM_YV12_PATCH_SHA:-}" ]; then
  git -C "$source_root/external/minigbm" apply "$minigbm_yv12_patch"
  commit_patch "$source_root/external/minigbm" 'Describe gbm_mesa YV12 buffers as three planes'
  changed=1
fi
if [ -n "${ALLOCATOR_PATCH_SHA:-}" ] &&
    [ "$(patch_sha "$repo_root/patches/android-hardware-libhardware/0001-luma-software-yuv-buffers.patch")" != "$ALLOCATOR_PATCH_SHA" ]; then
  printf 'error: allocator source changed; run a clean release build first\n' >&2
  exit 1
fi
if [ -z "${ALLOCATOR_PATCH_SHA:-}" ]; then
  python3 "$repo_root/scripts/android/integrate-software-gralloc.py" "$source_root"
  commit_patch "$source_root/hardware/libhardware" 'Luma software-YUV allocator'
  changed=1
fi
if [ "$(patch_sha "$hardware_patch")" != "${HARDWARE_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_pointer_patch")" != "${HARDWARE_POINTER_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_frame_patch")" != "${HARDWARE_FRAME_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_treatment_patch")" != "${HARDWARE_TREATMENT_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_lumaui_frame_patch")" != "${HARDWARE_LUMAUI_FRAME_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_window_behavior_patch")" != "${HARDWARE_WINDOW_BEHAVIOR_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_chrome_ownership_patch")" != "${HARDWARE_CHROME_OWNERSHIP_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_task_lifetime_patch")" != "${HARDWARE_TASK_LIFETIME_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_initial_resize_patch")" != "${HARDWARE_INITIAL_RESIZE_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_rpc_threadpool_patch")" != "${HARDWARE_RPC_THREADPOOL_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_buffer_bounds_patch")" != "${HARDWARE_BUFFER_BOUNDS_PATCH_SHA:-}" ] ||
    [ "$(patch_sha "$hardware_configure_lock_patch")" != "${HARDWARE_CONFIGURE_LOCK_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_native_clipboard_patch")" != "${HARDWARE_NATIVE_CLIPBOARD_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_clipboard_transfer_patch")" != "${HARDWARE_CLIPBOARD_TRANSFER_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_task_admission_patch")" != "${HARDWARE_TASK_ADMISSION_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_task_channel_patch")" != "${HARDWARE_TASK_CHANNEL_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_app_settings_patch")" != "${HARDWARE_APP_SETTINGS_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_desktop_canvas_patch")" != "${HARDWARE_DESKTOP_CANVAS_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_handheld_fill_patch")" != "${HARDWARE_HANDHELD_FILL_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_text_input_patch")" != "${HARDWARE_TEXT_INPUT_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_video_layer_patch")" != "${HARDWARE_VIDEO_LAYER_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_touch_density_patch")" != "${HARDWARE_TOUCH_DENSITY_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_task_calls_patch")" != "${HARDWARE_TASK_CALLS_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_frame_pace_patch")" != "${HARDWARE_FRAME_PACE_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_colour_order_patch")" != "${HARDWARE_COLOUR_ORDER_PATCH_SHA:-}" ] || \
    [ "$(patch_sha "$hardware_follow_screen_patch")" != "${HARDWARE_FOLLOW_SCREEN_PATCH_SHA:-}" ]; then
  git -C "$hardware_root" reset --hard -q "$HARDWARE_OFFICIAL_HEAD"
  git -C "$hardware_root" clean -fdq
  git -C "$hardware_root" apply --binary "$hardware_patch"
  git -C "$hardware_root" apply "$hardware_pointer_patch"
  git -C "$hardware_root" apply "$hardware_frame_patch"
  git -C "$hardware_root" apply "$hardware_treatment_patch"
  git -C "$hardware_root" apply "$hardware_lumaui_frame_patch"
  git -C "$hardware_root" apply "$hardware_window_behavior_patch"
  git -C "$hardware_root" apply "$hardware_chrome_ownership_patch"
  git -C "$hardware_root" apply "$hardware_task_lifetime_patch"
  git -C "$hardware_root" apply "$hardware_initial_resize_patch"
  git -C "$hardware_root" apply "$hardware_rpc_threadpool_patch"
  git -C "$hardware_root" apply "$hardware_buffer_bounds_patch"
  git -C "$hardware_root" apply "$hardware_configure_lock_patch"
  git -C "$hardware_root" apply "$hardware_native_clipboard_patch"
  git -C "$hardware_root" apply "$hardware_clipboard_transfer_patch"
  git -C "$hardware_root" apply "$hardware_task_admission_patch"
  git -C "$hardware_root" apply "$hardware_task_channel_patch"
  git -C "$hardware_root" apply "$hardware_app_settings_patch"
  git -C "$hardware_root" apply "$hardware_desktop_canvas_patch"
  git -C "$hardware_root" apply "$hardware_handheld_fill_patch"
  git -C "$hardware_root" apply --binary "$hardware_text_input_patch"
  git -C "$hardware_root" apply "$hardware_video_layer_patch"
  git -C "$hardware_root" apply "$hardware_touch_density_patch"
  git -C "$hardware_root" apply "$hardware_task_calls_patch"
  git -C "$hardware_root" apply "$hardware_frame_pace_patch"
  git -C "$hardware_root" apply "$hardware_colour_order_patch"
  git -C "$hardware_root" apply "$hardware_follow_screen_patch"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-clipboard-transfer.h" "$hardware_root/hwcomposer/luma-clipboard-transfer.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-rgb-copy-bounds.h" "$hardware_root/hwcomposer/luma-rgb-copy-bounds.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-task-lifetime.h" "$hardware_root/hwcomposer/luma-task-lifetime.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-task-calls.h" "$hardware_root/hwcomposer/luma-task-calls.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-window-callbacks.h" "$hardware_root/hwcomposer/luma-window-callbacks.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-task-resize.h" "$hardware_root/hwcomposer/luma-task-resize.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-app-settings-channel.h" "$hardware_root/hwcomposer/luma-app-settings-channel.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/luma-desktop-canvas.h" "$hardware_root/hwcomposer/luma-desktop-canvas.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/Figtree-OFL.txt" "$hardware_root/hwcomposer/fonts/OFL.txt"
  for header in luma-window-frame.h luma-frame-tokens.h luma-frame-glyphs.h; do
    cmp "$repo_root/src/luma-platform/compat/$header" "$hardware_root/hwcomposer/$header"
  done
  commit_patch "$hardware_root" 'Prairie native Android window chrome'
  changed=1
fi
if [ "$(patch_sha "$lineage_task_lifetime_patch")" != "${LINEAGE_TASK_LIFETIME_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$lineage_notification_patch")" != "${LINEAGE_NOTIFICATION_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$lineage_admission_patch")" != "${LINEAGE_ADMISSION_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$lineage_clipboard_patch")" != "${LINEAGE_CLIPBOARD_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$lineage_reply_patch")" != "${LINEAGE_REPLY_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$lineage_icon_patch")" != "${LINEAGE_ICON_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$lineage_bridge_patch")" != "${LINEAGE_BRIDGE_PATCH_SHA:-}" ]; then
  git -C "$lineage_root" reset --hard -q "$lineage_official_head"
  git -C "$lineage_root" clean -fdq
  git -C "$lineage_root" apply "$lineage_task_lifetime_patch"
  git -C "$lineage_root" apply "$lineage_notification_patch"
  git -C "$lineage_root" apply "$lineage_admission_patch"
  git -C "$lineage_root" apply "$lineage_clipboard_patch"
  git -C "$lineage_root" apply "$lineage_reply_patch"
  git -C "$lineage_root" apply "$lineage_icon_patch"
  git -C "$lineage_root" apply "$lineage_bridge_patch"
  cmp "$repo_root/patches/android-lineage-sdk/java/HostCallerPolicy.java" \
    "$lineage_root/lineage/lib/main/java/org/lineageos/platform/internal/HostCallerPolicy.java"
  cmp "$repo_root/patches/android-lineage-sdk/java/NotificationReplyDispatcher.java" \
    "$lineage_root/lineage/lib/main/java/org/lineageos/platform/internal/NotificationReplyDispatcher.java"
  commit_patch "$lineage_root" 'Luma authoritative Android task removal'
  changed=1
fi
cmp "$repo_root/patches/android-lineage-sdk/java/HostCallerPolicy.java" \
  "$lineage_root/lineage/lib/main/java/org/lineageos/platform/internal/HostCallerPolicy.java"
cmp "$repo_root/patches/android-lineage-sdk/java/NotificationReplyDispatcher.java" \
  "$lineage_root/lineage/lib/main/java/org/lineageos/platform/internal/NotificationReplyDispatcher.java"
if [ "$(patch_sha "$framework_patch")" != "${FRAMEWORK_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$framework_status_bar_patch")" != "${FRAMEWORK_STATUS_BAR_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$framework_orientation_patch")" != "${FRAMEWORK_ORIENTATION_PATCH_SHA:-}" ]; then
  git -C "$framework_root" reset --hard -q "$FRAMEWORK_OFFICIAL_HEAD"
  git -C "$framework_root" clean -fdq
  git -C "$framework_root" apply "$framework_patch"
  git -C "$framework_root" apply "$framework_status_bar_patch"
  git -C "$framework_root" apply "$framework_orientation_patch"
  commit_patch "$framework_root" 'Prairie host-owned Android window chrome'
  changed=1
fi
if [ "$(patch_sha "$device_patch")" != "${DEVICE_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$device_codec_patch")" != "${DEVICE_CODEC_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$device_input_method_patch")" != "${DEVICE_INPUT_METHOD_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$device_forced_density_patch")" != "${DEVICE_FORCED_DENSITY_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$device_microg_patch")" != "${DEVICE_MICROG_PATCH_SHA:-}" ] || \
   [ "$(patch_sha "$device_task_profiles_patch")" != "${DEVICE_TASK_PROFILES_PATCH_SHA:-}" ]; then
  git -C "$device_root" reset --hard -q "$DEVICE_OFFICIAL_HEAD"
  git -C "$device_root" clean -fdq
  git -C "$device_root" apply "$device_patch"
  git -C "$device_root" apply "$device_codec_patch"
  git -C "$device_root" apply "$device_input_method_patch"
  git -C "$device_root" apply "$device_forced_density_patch"
  git -C "$device_root" apply "$device_microg_patch"
  git -C "$device_root" apply "$device_task_profiles_patch"
  commit_patch "$device_root" 'Prairie Android product window policy'
  changed=1
fi
# microG's release APKs are pinned, not committed; place the verified files.
bash "$repo_root/scripts/android/fetch-microg.sh" "$device_root/microg"

if [ "$(patch_sha "$jelly_patch")" != "${JELLY_PATCH_SHA:-}" ]; then
  git -C "$jelly_root" reset --hard -q "$jelly_official_head"
  git -C "$jelly_root" clean -fdq
  git -C "$jelly_root" apply "$jelly_patch"
  commit_patch "$jelly_root" 'Consume browser navigation after successful app redirect'
  changed=1
fi
if [ "$(patch_sha "$libhidl_patch")" != "${LIBHIDL_PATCH_SHA:-}" ]; then
  git -C "$libhidl_root" reset --hard -q "$libhidl_official_head"
  git -C "$libhidl_root" clean -fdq
  git -C "$libhidl_root" apply "$libhidl_patch"
  commit_patch "$libhidl_root" 'Retain HIDL manager strong reference under lock'
  changed=1
fi

if [ "$(patch_sha "$vendor_extra_patch")" != "${VENDOR_EXTRA_PATCH_SHA:-}" ]; then
  git -C "$vendor_extra_root" reset --hard -q "$vendor_extra_official_head"
  git -C "$vendor_extra_root" clean -fdq
  git -C "$vendor_extra_root" apply "$vendor_extra_patch"
  commit_patch "$vendor_extra_root" 'Bound Android PC feature mount to one per boot'
  changed=1
fi

cmp "$repo_root/patches/android-hardware-waydroid/native/luma-task-resize.h" "$hardware_root/hwcomposer/luma-task-resize.h"
  cmp "$repo_root/patches/android-hardware-waydroid/native/Figtree-OFL.txt" "$hardware_root/hwcomposer/fonts/OFL.txt"
for header in luma-window-frame.h luma-frame-tokens.h luma-frame-glyphs.h; do
  cmp "$repo_root/src/luma-platform/compat/$header" "$hardware_root/hwcomposer/$header"
done
write_state
if [ "$changed" -eq 1 ]; then
  printf 'Prairie Waydroid incremental patches refreshed\n'
else
  printf 'Prairie Waydroid incremental source already current\n'
fi
