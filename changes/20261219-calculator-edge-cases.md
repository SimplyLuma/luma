---
type: fix
component: Apps
packages: [luma-calculator]
highlight: false
---
Summary: Fixed repeated equals, decimal points and signs in Calculator
Details: Pressing = again repeats powers, roots and mod too, and keeps long numbers exact. A decimal point after π or x² starts a new number, and an exponent takes no decimal point. Changing the sign of a very small answer no longer gives a wrong number.
