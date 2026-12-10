---
type: fix
component: Luma Connect
packages: [luma-continuity, luma-connect-sync]
highlight: false
---
Summary: Devices no longer sign in under a firmware revision such as "1.0"
Details: Signing in to Luma Connect suggests the computer's chosen name, then its model ("Zenbook A16 UX3607OA"), and never a bare revision number from the firmware. A device that already signed in under such a number is offered to Hop and Glide under its own name.
