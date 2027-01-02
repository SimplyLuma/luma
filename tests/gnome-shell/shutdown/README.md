# The Shell ends in order

Shell patch 0502 and mutter patches 0084 and 0085: a session that ends.

`run.sh OUT [OVERLAY]` starts a headless Shell, `state.js` puts it into a state
and ends it with SIGTERM, as the session does. It fails when the Shell does not
exit with 0, or says after that point that a destroyed object was used, a
handler was gone, a modal was given back twice or an actor was left for the
garbage collector. `STATES` chooses the states, `RUNS` how often each is run (3);
`OVERLAY` is a tree with `ui/` to lay over the installed Shell. It needs what
`../monitor-hotplug` needs and the typelib of luma-home-widgets, as root in a
container with an init (`podman run --init`), and runs alone in it. NOT-REACHED
means that the Shell did not start or get into the state: nothing was tested.

`panels-off.sh` is for the crash of mutter patch 0084, which needs real outputs
(a virtual machine's are enough): virtual monitors have no page flips. Run it as
root on a test machine where a person is signed in through GDM: it turns the
panels off, draws a frame and ends the Shell, `RUNS` times (5). It ends the
session each time.
