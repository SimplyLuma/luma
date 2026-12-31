---
type: fix
component: Messages
packages: [prairie-core-apps]
---
Summary: A message that went out is never shown as failed because the disk was busy
Details: Sending it again would have sent it twice. A message that couldn't be sent in time stays in its field and doesn't go out later on its own.
