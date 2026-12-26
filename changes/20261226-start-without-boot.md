---
type: fix
component: System
packages: [luma-boot-theme]
highlight: false
---
Summary: Luma starts when it has no separate /boot partition
Details: On such a computer the startup menu looked for Luma in the wrong place. New installations are right from the start, and the next update corrects computers that were installed this way.
