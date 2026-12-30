# A drag when the screen locks

Shell patch 0496. `lock.js` holds a dock icon with the virtual pointer, locks
the screen, lets go under the lock and unlocks: the drag is cancelled with the
lock, nothing of it is on the stage any more, no grab is left, and a later drag
works as before. On Shell .274 two of its six checks fail. A scenario for the harness in
`tests/gnome-shell/shelf-arrange` (`run.sh OUT ../drag-at-lock/lock.js`).
