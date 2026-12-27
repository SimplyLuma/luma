---
type: fix
component: Phone
packages: [luma-vitals, luma-vitals-charger]
---
Summary: A phone that is off no longer keeps restarting when you plug it in
Details: While a phone that is off charges, it now waits until its battery reports before it decides that the charger was unplugged. Before, a phone whose battery took longer than ten seconds switched off and started again, over and over. Seen on a Fairphone 6+.
