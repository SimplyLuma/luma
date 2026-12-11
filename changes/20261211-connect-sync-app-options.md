---
type: improvement
component: Connect Sync
packages: [luma-connect-sync]
highlight: false
---
Summary: Sync for apps checks every request's options
Details: Saving, deleting and fetching changes through Sync for apps now refuse options Sync doesn't know, so an app finds a mistake at once instead of having it ignored.
