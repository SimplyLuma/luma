# SPDX-License-Identifier: Apache-2.0
UP ?= upstream
CFLAGS ?= -O2 -g
override CFLAGS += -Wall -std=gnu11 -D_GNU_SOURCE -include sys/ioctl.h -Ishim -I$(UP) -I$(UP)/include
SRCS = $(UP)/ipc.c $(UP)/rpmb.c $(UP)/storage.c $(UP)/proxy.c $(UP)/trusty.c luma_compat.c

luma-trusty-storageproxyd: $(SRCS)
	$(CC) $(CFLAGS) -o $@ $(SRCS) $(LDFLAGS)

clean:
	rm -f luma-trusty-storageproxyd test_dirname

check: test_dirname.c shim/libgen.h
	$(CC) -Wall -o test_dirname test_dirname.c && ./test_dirname && echo "dirname shim: ok"
