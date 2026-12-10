// SPDX-License-Identifier: Apache-2.0
// Host replacements for storageproxyd's Android-only pieces.
#include <stdbool.h>
#include <stddef.h>
#include "checkpoint_handling.h"
#include "watchdog.h"

// Android's userdata checkpointing (Virtual A/B) does not exist on the host.
int is_data_checkpoint_active(bool* active) {
    if (active) *active = false;
    return 0;
}
bool is_gsi_running(void) { return false; }

// The upstream watchdog only logs slow requests; systemd's watchdog covers the host.
struct watcher* watch_start(const char* id, const struct storage_msg* request) {
    (void)id; (void)request;
    return NULL;
}
void watch_progress(struct watcher* watcher, const char* state) { (void)watcher; (void)state; }
void watch_finish(struct watcher* watcher) { (void)watcher; }
