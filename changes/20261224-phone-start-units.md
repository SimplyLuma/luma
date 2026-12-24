---
type: fix
component: Phone
highlight: false
---
Summary: Phones start without failed system services
Details: On a phone, Luma no longer tries to update a computer's bootloader or to mount a network file system the phone's kernel does not have. Both failed at every start and had no use there.
