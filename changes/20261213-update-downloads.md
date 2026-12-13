---
type: fix
component: Updates
packages: [luma-update]
---
Summary: System updates continue after a dropped connection
Details: When the connection drops or almost stops during a system update, the download goes on by itself and keeps the files it already has. The progress bar now shows how much is really downloaded, and stopping a download works again.
