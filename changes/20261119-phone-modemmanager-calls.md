---
type: fix
component: Phone
packages: [prairie-core-apps]
highlight: false
---
Summary: Calls ring on phones without VoLTE calling
Details: On a phone whose calls go through ModemManager instead of Luma's IMS service, an incoming call reached the modem and rang nowhere. It now rings, shows the call screen and can be answered.
