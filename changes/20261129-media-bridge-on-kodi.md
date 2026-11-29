---
type: improvement
component: Desktop
packages: [luma-media-bridge]
---
Summary: Media Bridge runs only once Kodi is installed
Details: The service that puts Kodi on the media controls ran on every system and checked for Kodi every 5 seconds. It now starts when Kodi is installed, saving about 17 MB of memory and the constant wakeups everywhere else.
