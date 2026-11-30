---
type: fix
component: Hop
packages: [luma-hop]
highlight: false
---
Summary: Devices stay in Hop
Details: A device that accepts Hop keeps offering itself while it waits, and again when its network changes, so it no longer drops out of the other devices' Hop list after ten minutes. A device that just restarted can connect again right away.
