---
type: fix
component: Luma Connect
packages: [luma-connect-sync]
highlight: false
---
Summary: Connect Sync asks the Hub far less often and keeps working while it is paused
Details: Moving windows no longer sets off a full sync, and reading your devices for Devices, Hop, Glide and Nearby no longer asks the Hub each time. If the Hub pauses this device, those lists stay as they were and Sync says when it goes on.
