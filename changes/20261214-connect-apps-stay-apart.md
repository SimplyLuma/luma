---
type: security
component: Luma Connect
packages: [luma-connect-sync]
highlight: false
---
Summary: Apps added under another account stay on the device
Details: After a device was signed in to another Luma account, an app that the first account didn't have on it before is no longer sent to that account when the list of apps reads empty or short for a while. Such an app stays on the device and is named under Apps in Luma Connect; so does an app added to that device later that the account doesn't already have, as the device can't tell the two apart. A device that already sent one takes its record back from the account on the next sync; the app stays installed.
