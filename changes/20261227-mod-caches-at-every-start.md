---
type: fix
component: Mods
packages: [luma-mods]
highlight: false
---
Summary: Every start is a few seconds shorter
Details: Luma rebuilt the icon, file-type and font caches at every start, although they were already right. It now does that only after a Mod was added or removed.
