---
type: fix
component: Power
packages: [luma-vitals, luma-vitals-power-guard]
highlight: false
---
Summary: No shutdown when the battery level is unknown
Details: If a device couldn't read its battery level, Luma could treat it as empty and turn it off a minute after it was plugged in. It now only shuts down when the battery is really empty.
