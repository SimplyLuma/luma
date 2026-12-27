---
type: fix
component: Beam
packages: [luma-nearbyd]
highlight: false
---
Summary: Beaming again right after stopping no longer hangs
Details: Two beams started within the same second were taken for one, and the second one never connected.
