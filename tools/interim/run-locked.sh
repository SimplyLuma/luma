#!/bin/bash
# run-locked.sh LOCKFILE COMMAND...: run COMMAND while holding LOCKFILE, or exit 75 at once when another run holds it.
# flock -o closes the lock before COMMAND starts: nothing COMMAND starts (a gpg-agent, a portal, a VM a test leaves
# behind) inherits it, so the lock ends when COMMAND ends. With `exec 7> lock; flock 7` every child got fd 7, and a
# test's daemon held a branch's lock for hours after its job had finished.
[ $# -ge 2 ] || { echo "usage: run-locked.sh LOCKFILE COMMAND..." >&2; exit 2; }
exec flock -n -o -E 75 "$1" "${@:2}"
