---
type: fix
component: Shell
packages: [gnome-shell]
highlight: false
---
Summary: The desktop no longer crashes when it ends right after the sound and video service stopped
Details: The part that watches for cameras in use could damage memory when PipeWire had just stopped.
