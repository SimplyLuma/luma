---
type: improvement
component: Messages
packages: [prairie-core-apps]
highlight: false
waits-for: org.projectluma.Messages
---
Summary: Conversations open and send faster
Details: Messages asks its background service for a whole conversation at once instead of message by message, so opening one, sending and a new message hold the window up far less.
