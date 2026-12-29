#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Print the options a libsqlite3 was built with, one per line, without the compiler's version."""
import ctypes
import os
import sys

library = ctypes.CDLL(os.path.abspath(sys.argv[1]))
library.sqlite3_compileoption_get.restype = ctypes.c_char_p
number = 0
while (option := library.sqlite3_compileoption_get(number)) is not None:
    if not option.startswith(b'COMPILER='):
        print(option.decode())
    number += 1
