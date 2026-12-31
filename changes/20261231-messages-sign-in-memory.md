---
type: fix
component: Messages
packages: [prairie-core-apps]
highlight: false
---
Summary: Signing in to Google Messages no longer runs out of memory
Details: The browser window for signing in counted against the small amount of memory Messages may use in the background, so it crawled or was closed, and Messages with it. It now has its own.
