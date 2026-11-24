/* SPDX-License-Identifier: Apache-2.0 */
/* liblog subset for storageproxyd on Linux: messages go to stderr (journald). */
#pragma once
#include <stdio.h>
#include <stdlib.h>
#ifndef LOG_TAG
#define LOG_TAG "storageproxyd"
#endif
#define LUMA_LOG(level, ...) (fprintf(stderr, "<%d>" LOG_TAG ": ", level), fprintf(stderr, __VA_ARGS__))
#define ALOGE(...) LUMA_LOG(3, __VA_ARGS__)
#define ALOGW(...) LUMA_LOG(4, __VA_ARGS__)
#define ALOGI(...) LUMA_LOG(6, __VA_ARGS__)
#define ALOGD(...) ((void)0)
#define ALOGV(...) ((void)0)
#define LOG_ALWAYS_FATAL(...) (LUMA_LOG(2, __VA_ARGS__), abort())
#define ANDROID_LOG_DEBUG 3
#define ANDROID_LOG_INFO 4
#define ANDROID_LOG_WARN 5
#define ANDROID_LOG_ERROR 6
#define LOG_PRI(priority, tag, ...) \
    ((priority) >= ANDROID_LOG_INFO ? (fprintf(stderr, "%s: ", tag), fprintf(stderr, __VA_ARGS__), fputc('\n', stderr)) : 0)
