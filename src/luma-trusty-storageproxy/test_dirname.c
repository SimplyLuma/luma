// SPDX-License-Identifier: Apache-2.0
#include <assert.h>
#include <string.h>
#include "shim/libgen.h"
int main(void) {
    char path[] = "/data/vendor/ss/persist/0";
    char* parent = dirname(path);
    assert(strcmp(path, "/data/vendor/ss/persist/0") == 0);  /* argument untouched */
    assert(strcmp(parent, "/data/vendor/ss/persist") == 0);
    assert(strcmp(dirname(parent), "/data/vendor/ss") == 0);  /* result fed back in */
    return 0;
}
