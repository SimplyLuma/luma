---
type: fix
component: Glide
packages: [luma-glide, luma-connect-sync]
---
Summary: Glide reconnects after a device changes networks
Details: A device offers its new address within seconds of joining or leaving a network, and offers only addresses other devices on the LAN can reach. Crossing to another device no longer bounces back right away, and phones stay awake while controlled.
