---
type: improvement
component: Messages
packages: [prairie-core-apps]
highlight: false
waits-for: org.projectluma.Messages
---
Summary: Conversations open and send without a pause
Details: Messages asks its background service for a whole conversation at once instead of message by message, so opening one, sending and a new message no longer hold the window up.
