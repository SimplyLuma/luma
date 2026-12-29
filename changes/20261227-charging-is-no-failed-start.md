---
type: fix
component: Updates
packages: [luma-update, luma-os-remote]
highlight: false
---
Summary: Charging a phone that is off no longer undoes an update
Details: When a phone is off and you plug it in, it starts just far enough to charge. After an update, three such starts could bring the previous version back, although the new one was fine. They no longer count.
