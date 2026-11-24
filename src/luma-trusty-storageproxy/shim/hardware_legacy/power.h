/* SPDX-License-Identifier: Apache-2.0 */
/* Wakelocks through the kernel's /sys/power/wake_lock (CONFIG_PM_WAKELOCKS); a
 * missing interface is not an error. */
#pragma once
#include <fcntl.h>
#include <string.h>
#include <unistd.h>
#define PARTIAL_WAKE_LOCK 1
static inline int luma_wake_write(const char* path, const char* id) {
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t n = write(fd, id, strlen(id));
    close(fd);
    return n < 0 ? -1 : 0;
}
static inline int acquire_wake_lock(int lock, const char* id) { (void)lock; return luma_wake_write("/sys/power/wake_lock", id); }
static inline int release_wake_lock(const char* id) { return luma_wake_write("/sys/power/wake_unlock", id); }
