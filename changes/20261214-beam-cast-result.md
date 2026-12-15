---
type: fix
component: Beam
packages: [luma-nearbyd]
highlight: false
---
Summary: The cast command no longer misses a quick answer
Details: When a screen answered or refused at once, the luma-nearby command could keep waiting for a result that had already come. It now listens before it starts.
