/* SPDX-License-Identifier: Apache-2.0 */
/* storage.c relies on Bionic's dirname(), which leaves its argument alone and
 * returns a separate buffer. glibc's dirname() truncates the argument in place,
 * which would make storage.c open the parent directory instead of the file. */
#pragma once
#include <limits.h>
#include <string.h>
extern char* luma_glibc_dirname(char* path) __asm__("dirname");
/* Two buffers, used in turn, so a result can be passed straight back in
 * (storage.c's sync_parent(dirname(path)) does exactly that). */
static inline char* luma_dirname(const char* path) {
    static __thread char buffers[2][PATH_MAX];
    static __thread int next;
    char* buffer = buffers[next];
    next ^= 1;
    if (!path) return luma_glibc_dirname(NULL);
    size_t length = strnlen(path, PATH_MAX - 1);
    memmove(buffer, path, length);
    buffer[length] = '\0';
    return luma_glibc_dirname(buffer);
}
#define dirname luma_dirname
