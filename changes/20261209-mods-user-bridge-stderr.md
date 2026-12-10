---
type: fix
component: Mods
packages: [luma-mods]
---
Summary: Turning a desktop off no longer stalls
Details: Turning a desktop on or off from a terminal whose output went to a file could cut the system service manager off the system bus, so the change waited on timeouts and stopped half way. The Mods engine no longer hands that output to the service manager.
