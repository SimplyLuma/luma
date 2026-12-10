/* SPDX-License-Identifier: Apache-2.0 */
/* glibc declares struct iovec in <sys/uio.h>; the kernel UAPI header would redefine it. */
#pragma once
#include <sys/uio.h>
#ifndef UIO_MAXIOV
#define UIO_MAXIOV 1024
#endif
