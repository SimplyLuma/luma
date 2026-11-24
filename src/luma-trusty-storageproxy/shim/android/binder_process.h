/* SPDX-License-Identifier: Apache-2.0 */
/* No binder on the host: the thread pool only served the wakelock service. */
#pragma once
static inline void ABinderProcess_setThreadPoolMaxThreadCount(unsigned n) { (void)n; }
static inline void ABinderProcess_startThreadPool(void) {}
