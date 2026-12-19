---
type: fix
component: Displays
packages: [mutter, mutter-common]
highlight: false
---
Summary: The desktop comes back after sleep when a display is refused
Details: If the screen setup is refused after waking from sleep, for example while an external monitor reconnects, the desktop reads the screens again and retries once. Before, it could stay frozen until a monitor was plugged in again.
