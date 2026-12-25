/* SPDX-License-Identifier: Apache-2.0 */
/* A window pulled out of the remote screen (docs/borrow/shell.md, "The drag"): this window only notices that a drag
 * leaves the picture and tells the Shell, which finds out whether a window is being moved there and takes over. */
#pragma once
#include "luma-hop-remote-view.h"

/* @device: where the screen is from (Connect Sync's id). Watches @view for its whole life. */
void hop_pull_watch(LumaHopRemoteView *view, const char *device);
