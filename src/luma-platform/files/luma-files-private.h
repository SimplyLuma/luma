/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "luma-files.h"

/* The words are Filer's: its catalogue translates them wherever they appear. */
const char *_luma_files_gettext  (const char *message);
const char *_luma_files_ngettext (const char *one, const char *many, gulong n);

gboolean    _luma_files_item_absorb       (LumaFilesItem *self, LumaFilesItem *fresh);
gboolean    _luma_files_item_state_passed (LumaFilesItem *self);
const char *_luma_files_item_key          (LumaFilesItem *self);
