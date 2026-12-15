---
type: security
component: Luma Connect
packages: [luma-connect-sync]
highlight: false
---
Summary: An app syncs with the account that was signed in when it was installed
Details: When a device was used with more than one Luma account, an app installed under one account could reach another account's devices after the list of apps read empty for a while. Each app now belongs to the account that was signed in when it was installed, from the install time the device keeps, so it is never sent to another account, whatever the list reads later. Apps installed after signing back in sync and follow you as before. Where the device can't tell when an app was installed, the app stays on this device and Luma Connect offers to sync it with the account. A device that already sent such an app takes its record back from the account; the app stays installed.
