---
type: fix
component: Shell
packages: [gnome-shell]
highlight: false
---
Summary: The volume comes back when the sound service was away for longer
Details: Where the address of the sound service is set by hand, the volume stayed missing from Quick Options until the next login when the service took more than five seconds to come back.
