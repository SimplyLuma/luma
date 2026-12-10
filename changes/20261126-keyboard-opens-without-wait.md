---
type: fix
component: Shell
packages: [gnome-shell, gnome-shell-common]
highlight: false
---
Summary: The on-screen keyboard shows as soon as a text field is focused
Details: The keyboard waited 300 ms after a text field took the focus before it appeared, on the phone's own screen only. It now opens at once, as it already did on a second monitor.
