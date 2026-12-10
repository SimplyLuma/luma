#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# acls.py <dir> strip|strip-dir|check: remove or count POSIX ACL xattrs under <dir> (strip-dir: that
# folder only). check exits 1 if any are found.
import os
import sys

root, mode = sys.argv[1], sys.argv[2]
n = 0
walk = [(root, [], [])] if mode == "strip-dir" else os.walk(root)
for d, dirs, files in walk:
    for p in [d] + [os.path.join(d, f) for f in files]:
        for a in ("system.posix_acl_access", "system.posix_acl_default"):
            try:
                if mode.startswith("strip"):
                    os.removexattr(p, a, follow_symlinks=False)
                else:
                    os.getxattr(p, a, follow_symlinks=False)
                n += 1
            except OSError:
                pass
print(f"posix ACLs {mode}: {n} under {root}")
sys.exit(1 if mode == "check" and n else 0)
