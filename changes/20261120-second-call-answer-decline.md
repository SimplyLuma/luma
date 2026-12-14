---
type: fix
component: Shell
packages: [gnome-shell, gnome-shell-common]
---
Summary: Answer and Decline work on every call
Details: After a call answered while the phone was unlocked, the next ringing call's Answer and Decline did nothing: the call screen kept the first call's buttons, which acted on that call's closed notification. They now act on the call on screen.
