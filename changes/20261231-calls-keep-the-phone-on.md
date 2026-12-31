---
type: fix
component: Phone
packages: [luma-guards, luma-update, luma-fp6-platform, gnome-shell]
---
Summary: A call no longer ends because the phone looks after itself
Details: While a call runs, the phone doesn't restart after a failed update, turn off at 2% battery, go to sleep or change its network settings by itself. After an emergency call, repairs that would interrupt the mobile network wait another 15 minutes, in case the emergency centre calls back. Power Off and Restart ask first during a call, and do it if you say so.
