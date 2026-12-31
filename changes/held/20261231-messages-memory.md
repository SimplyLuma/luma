---
type: fix
component: Messages
packages: [prairie-core-apps]
highlight: false
waits-for: org.projectluma.Messages
---
Summary: Messages no longer takes more and more memory
Details: Each time a conversation was drawn again, for a new message or a tick mark, everything drawn before stayed in memory. In a window that was open for long, or with a long conversation, that could take all of it.
