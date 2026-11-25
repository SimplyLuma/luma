---
type: fix
component: Phone
packages: [prairie-core-apps]
highlight: false
---
Summary: Calls ring on phones without VoLTE calling
Details: On a phone whose calls go through ModemManager instead of Luma's IMS service, an incoming call reached the modem and rang nowhere. It now rings, shows the call screen and can be answered. Recents in an open Phone window now also lists calls answered on the call screen; before, it showed them only after Phone was closed and opened again. Phone can also place calls on such phones (it said to pair a phone in Connect), and a call declined on the call screen appears once in Recents instead of twice. Mute and speaker in the call screen work on phones with callaudiod (they ran tools the Phone sandbox lacks).
