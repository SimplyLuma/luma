---
type: fix
component: Updates
packages: [luma-update, luma-os-remote]
highlight: false
---
Summary: Going back after a failed update survives a power cut
Details: When an update can’t start, Luma returns to the version before it. If the power went or you restarted in the seconds while it did, the failed update could be started again and again. Now it always comes back.
