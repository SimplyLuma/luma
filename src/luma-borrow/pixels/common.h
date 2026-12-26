/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include "luma-borrow-pixels.h"

#include <pthread.h>
#include <stdlib.h>
#include <string.h>

/* Columns of the picture, and rows of a JPEG block. */
#define COLUMN 32
#define PHOTO_ROWS 16
#define MAX_SLICES 64
/* A strip of photo blocks is one JPEG picture; libjpeg stops at 65500. */
#define MAX_STRIP 65488

enum {
  OP_SKIP = 0,   /* as in base */
  OP_MOVE = 1,   /* i16 dx, i16 dy: from base */
  OP_FLAT = 2,   /* u32 colour */
  OP_NEW = 3,    /* pixels */
  OP_DELTA = 4,  /* i16 dx, i16 dy: pixels, added to base bytewise */
  OP_INDEX = 5,  /* u8 count, colours for the end of the slice's table; then its places, one byte a pixel */
  OP_SMOOTH = 6, /* bytes against their left and upper neighbours, by channel */
  OP_PHOTO = 7,  /* JPEG, in the strip of the slice */
  OP_INDEX_NEW = 8, /* as OP_INDEX, with an empty table */
};

typedef void (*PoolJob) (void *data, int item, int worker);
typedef struct Pool Pool;
Pool *pool_new (int threads);
void pool_free (Pool *pool);
/* Otherwise with the first job that is worth it. */
void pool_start (Pool *pool);
int pool_size (const Pool *pool);
void pool_run (Pool *pool, PoolJob job, void *data, int items);

static inline int min_int (int a, int b) { return a < b ? a : b; }
static inline int max_int (int a, int b) { return a > b ? a : b; }
static inline void put16 (uint8_t *p, int v) { p[0] = (uint8_t) v; p[1] = (uint8_t) (v >> 8); }
static inline void put32 (uint8_t *p, uint32_t v) { p[0] = (uint8_t) v; p[1] = (uint8_t) (v >> 8); p[2] = (uint8_t) (v >> 16); p[3] = (uint8_t) (v >> 24); }
static inline int get16 (const uint8_t *p) { return p[0] | p[1] << 8; }
static inline int get16s (const uint8_t *p) { return (int16_t) get16 (p); }
static inline uint32_t get32 (const uint8_t *p) { return p[0] | (uint32_t) p[1] << 8 | (uint32_t) p[2] << 16 | (uint32_t) p[3] << 24; }
