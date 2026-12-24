---
type: fix
component: Phone
packages: [callaudiod]
---
Summary: Call audio service no longer crashes at startup
Details: On some phones the service that switches a call between the earpiece and the speaker crashed every time the phone started. It now starts normally there. Phones where it already worked behave as before.
