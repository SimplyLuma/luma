---
type: fix
component: Sync
packages: [luma-connect-sync]
highlight: false
---
Summary: A slow USB stick no longer holds up Sync
Details: While an app's data was updated from another device, Sync waited until every connected drive had finished writing. It now waits only for the drive the data is on.
