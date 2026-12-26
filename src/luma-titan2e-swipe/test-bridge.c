// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 Murat Angin
// Drive the input method callbacks without a seat, server or input device.
#include <assert.h>
#include "bridge.c"

int main(void) {
  assert(!enabled());
  activate(NULL, NULL);
  done(NULL, NULL);
  unsigned old = session_id();
  assert(enabled() && prefix() < 0);
  text(NULL, NULL, "Hello", 5, 5);
  assert(prefix() == 1);
  text(NULL, NULL, "Hello. ", 7, 7);
  assert(prefix() == 2);
  text(NULL, NULL, "text", 1, 2);
  assert(prefix() == 0);
  content(NULL, NULL, 0x40, 0);
  done(NULL, NULL);
  assert(!enabled());
  content(NULL, NULL, 0x80, 0);
  done(NULL, NULL);
  assert(!enabled());
  for (unsigned p = 0; p <= 13; ++p) {
    content(NULL, NULL, 0, p);
    done(NULL, NULL);
    assert(enabled() == (p == 0 || p == 1 || p == 7));
  }
  deactivate(NULL, NULL);
  done(NULL, NULL);
  assert(!enabled() && !write_ime(old, "stale", 0));
  activate(NULL, NULL);
  done(NULL, NULL);
  assert(enabled() && old != session_id() && !write_ime(old, "stale", 0));
  unavailable(NULL, NULL);
  assert(!enabled());
}
