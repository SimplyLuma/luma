/* SPDX-License-Identifier: Apache-2.0 */
#define _GNU_SOURCE
#include "common.h"

#include <signal.h>
#include <stdatomic.h>
#include <unistd.h>

struct Pool
{
  int threads, started;
  pthread_t *ids;
  pthread_mutex_t lock;
  pthread_cond_t wake, done;
  unsigned round;
  int busy;
  bool quit;
  PoolJob job;
  void *data;
  int items;
  atomic_int next;
};

typedef struct { Pool *pool; int worker; } Start;

static void
work (Pool *pool, int worker)
{
  int item;

  while ((item = atomic_fetch_add (&pool->next, 1)) < pool->items)
    pool->job (pool->data, item, worker);
}

static void *
worker_main (void *data)
{
  Start start = *(Start *) data;
  Pool *pool = start.pool;
  unsigned seen = 0;

  free (data);
  pthread_mutex_lock (&pool->lock);
  for (;;)
    {
      while (pool->round == seen && !pool->quit)
        pthread_cond_wait (&pool->wake, &pool->lock);
      if (pool->quit)
        break;
      seen = pool->round;
      pthread_mutex_unlock (&pool->lock);
      work (pool, start.worker);
      pthread_mutex_lock (&pool->lock);
      if (--pool->busy == 0)
        pthread_cond_signal (&pool->done);
    }
  pthread_mutex_unlock (&pool->lock);
  return NULL;
}

Pool *
pool_new (int threads)
{
  Pool *pool = calloc (1, sizeof *pool);

  if (!pool)
    return NULL;
  if (threads <= 0)
    {
      long cpus = sysconf (_SC_NPROCESSORS_ONLN);

      threads = max_int (1, min_int (4, (int) (cpus / 2)));
    }
  pool->threads = min_int (threads, 16);
  pool->ids = calloc ((size_t) pool->threads, sizeof *pool->ids);
  if (!pool->ids)
    {
      free (pool);
      return NULL;
    }
  pthread_mutex_init (&pool->lock, NULL);
  pthread_cond_init (&pool->wake, NULL);
  pthread_cond_init (&pool->done, NULL);
  return pool;
}

/* Threads start with the first job that is worth it. Fewer than wanted is fine. */
static void
pool_start (Pool *pool)
{
  sigset_t all, old;

  sigfillset (&all);
  pthread_sigmask (SIG_BLOCK, &all, &old);
  while (pool->started < pool->threads - 1)
    {
      Start *start = malloc (sizeof *start);

      if (!start)
        break;
      *start = (Start) { pool, pool->started + 1 };
      if (pthread_create (&pool->ids[pool->started], NULL, worker_main, start))
        {
          free (start);
          pool->threads = pool->started + 1;
          break;
        }
      pool->started++;
    }
  pthread_sigmask (SIG_SETMASK, &old, NULL);
}

void
pool_free (Pool *pool)
{
  if (!pool)
    return;
  pthread_mutex_lock (&pool->lock);
  pool->quit = true;
  pthread_cond_broadcast (&pool->wake);
  pthread_mutex_unlock (&pool->lock);
  for (int i = 0; i < pool->started; i++)
    pthread_join (pool->ids[i], NULL);
  pthread_mutex_destroy (&pool->lock);
  pthread_cond_destroy (&pool->wake);
  pthread_cond_destroy (&pool->done);
  free (pool->ids);
  free (pool);
}

int
pool_size (const Pool *pool)
{
  return pool->threads;
}

void
pool_run (Pool *pool, PoolJob job, void *data, int items)
{
  if (items <= 0)
    return;
  if (items == 1 || pool->threads == 1)
    {
      for (int i = 0; i < items; i++)
        job (data, i, 0);
      return;
    }
  /* A worker counts itself off only after its first look at a round, so all have to be there. */
  if (pool->started < pool->threads - 1)
    pool_start (pool);
  pthread_mutex_lock (&pool->lock);
  pool->job = job;
  pool->data = data;
  pool->items = items;
  atomic_store (&pool->next, 0);
  pool->busy = pool->started;
  pool->round++;
  pthread_cond_broadcast (&pool->wake);
  pthread_mutex_unlock (&pool->lock);
  work (pool, 0);
  pthread_mutex_lock (&pool->lock);
  while (pool->busy)
    pthread_cond_wait (&pool->done, &pool->lock);
  pthread_mutex_unlock (&pool->lock);
}
