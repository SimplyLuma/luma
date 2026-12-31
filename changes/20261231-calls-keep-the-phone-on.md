---
type: fix
component: Phone
packages: [luma-guards, luma-update, luma-fp6-platform]
---
Summary: A call no longer ends because the phone looks after itself
Details: While a call runs, the phone doesn't restart after a failed update, turn off at 2% battery, go to sleep or change its network settings by itself. After an emergency call, repairs that would interrupt the mobile network wait another 15 minutes, in case the emergency centre calls back. During a call Restart and Power Off do nothing; end the call first.
