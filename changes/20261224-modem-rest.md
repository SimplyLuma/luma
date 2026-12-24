---
type: improvement
component: Phone
packages: [luma-modem-rest, prairie-core-apps]
highlight: false
---
Summary: A phone whose line is refused no longer searches all day
Details: A modem that a network turns away kept searching and drained the battery. It now rests between tries, 1, 5, 15 and then every 30 minutes, and tries at once when the SIM changes, mobile is switched on, Phone is opened or a call is placed. Emergency numbers can be dialled without a working line, without a SIM and with mobile switched off; the radio is powered up first.
