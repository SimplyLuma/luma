---
type: fix
component: Messages
packages: [prairie-core-apps]
---
Summary: A busy disk no longer holds up what comes in or turns away the next message
Details: After one change to Messages' store had waited too long for another, new messages stayed out of sight and the next one sent was refused once.
