---
type: fix
component: Settings
packages: [gnome-control-center, gnome-control-center-filesystem]
highlight: false
---
Summary: Sound in Settings no longer shows devices that are gone
Details: When the sound service stops, the Sound page clears its outputs and levels and fills them again when it's back. In Volume mixer, pressing another output now switches to it.
