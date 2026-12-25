// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 Murat Angin
// Shape matching in key pitches. Each dictionary entry owns one ideal
// trajectory.
#include <math.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#define N 32
#define MAXWORDS 60000
#define SHORTLIST 192
typedef struct {
  float x, y;
} Point;
typedef struct {
  Point p[N];
  float length, freq;
  int id;
} Word;
typedef struct {
  Word *words;
  int used;
} Model;
typedef struct {
  float cost;
  int id;
} Match;

static float d2(Point a, Point b) {
  float x = a.x - b.x, y = a.y - b.y;
  return x * x + y * y;
}
static int sample(Word *w, const Point *p, int n) {
  if (n < 2 || n > 1024)
    return 0;
  float arc[1024] = {0};
  for (int i = 1; i < n; i++)
    arc[i] = arc[i - 1] + sqrtf(d2(p[i - 1], p[i]));
  w->length = arc[n - 1];
  if (!(w->length > 0.2f) || !isfinite(w->length))
    return 0;
  w->p[0] = p[0];
  w->p[N - 1] = p[n - 1];
  for (int i = 1, j = 1; i < N - 1; i++) {
    float s = w->length * i / (N - 1);
    while (j < n - 1 && arc[j] < s)
      j++;
    float f = (s - arc[j - 1]) / fmaxf(arc[j] - arc[j - 1], 1e-6f);
    w->p[i] = (Point){p[j - 1].x + (p[j].x - p[j - 1].x) * f,
                      p[j - 1].y + (p[j].y - p[j - 1].y) * f};
  }
  return 1;
}
Model *create(void) {
  Model *m = calloc(1, sizeof(*m));
  if (m && !(m->words = calloc(MAXWORDS, sizeof(Word)))) {
    free(m);
    return NULL;
  }
  return m;
}
void release(Model *m) {
  if (m) {
    free(m->words);
    free(m);
  }
}
int add_word(Model *m, const char *s, int id, float freq) {
  Point p[32];
  int n = 0;
  static const char keys[] = "qwertyuiopasdfghjkl  zxcvbnm";
  for (; *s && n < 32; s++) {
    const char *k = strchr(keys, *s);
    if (!k || *k == ' ')
      return 0;
    int i = (int)(k - keys);
    Point q = {(float)(i % 10), i / 10 * 1.15f};
    if (!n || d2(q, p[n - 1]) > 0)
      p[n++] = q;
  }
  if (m->used == MAXWORDS)
    return -1;
  Word *w = m->words + m->used;
  if (!sample(w, p, n))
    return 0;
  w->id = id;
  w->freq = freq;
  m->used++;
  return 1;
}
static int compare(const void *a, const void *b) {
  float x = ((const Match *)a)->cost, y = ((const Match *)b)->cost;
  return (x > y) - (x < y);
}
static float warp(const Point *a, const Point *b) {
  float prev[N + 1], curr[N + 1];
  for (int i = 0; i <= N; i++)
    prev[i] = 1e8f;
  prev[0] = 0;
  for (int i = 1; i <= N; i++) {
    int lo = i > 5 ? i - 5 : 1, hi = i + 5 < N ? i + 5 : N;
    curr[lo - 1] = 1e8f;
    for (int j = lo; j <= hi; j++) {
      float v = prev[j] < curr[j - 1] ? prev[j] : curr[j - 1];
      v += 0.014f;
      curr[j] = d2(a[i - 1], b[j - 1]) + (v < prev[j - 1] ? v : prev[j - 1]);
    }
    if (hi < N)
      curr[hi + 1] = 1e8f;
    memcpy(prev + lo - 1, curr + lo - 1,
           (hi - lo + 2 + (hi < N)) * sizeof(float));
  }
  return prev[N] / N;
}
int rank_trace(Model *m, const Point *p, int n, Match *out, int want) {
  Word trace;
  if (!sample(&trace, p, n) || want < 1 || want > SHORTLIST)
    return 0;
  Match tmp[SHORTLIST * 2];
  int found = 0;
  for (int i = 0; i < m->used; i++) {
    Word *w = m->words + i;
    float ds = d2(trace.p[0], w->p[0]), de = d2(trace.p[N - 1], w->p[N - 1]);
    if (ds > 2.56f || de > 2.56f)
      continue;
    float dl = (trace.length - w->length) / (w->length + 2);
    if (dl < -.60f || dl > 1.2f)
      continue;
    float err = 0;
    for (int j = 1; j < N; j += 2)
      err += d2(trace.p[j], w->p[j]);
    float rough = err / (N / 2) + .32f * (ds + de) + .32f * dl * dl -
                  .032f * (w->freq - 4);
    if (rough > 3.5f)
      continue;
    tmp[found++] = (Match){rough, i};
    if (found == SHORTLIST * 2) {
      qsort(tmp, found, sizeof(Match), compare);
      found = SHORTLIST;
    }
  }
  qsort(tmp, found, sizeof(Match), compare);
  if (found > SHORTLIST)
    found = SHORTLIST;
  for (int j = 0; j < found; j++) {
    Word *w = m->words + tmp[j].id;
    float ends = d2(trace.p[0], w->p[0]) + d2(trace.p[N - 1], w->p[N - 1]);
    float dl = (trace.length - w->length) / (w->length + 2);
    tmp[j] = (Match){.69f * warp(trace.p, w->p) + .18f * tmp[j].cost +
                         .16f * ends + .32f * dl * dl - .024f * (w->freq - 4),
                     w->id};
  }
  qsort(tmp, found, sizeof(Match), compare);
  if (found > want)
    found = want;
  memcpy(out, tmp, found * sizeof(Match));
  return found;
}
