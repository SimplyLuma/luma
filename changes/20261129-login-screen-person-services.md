---
type: fix
component: Desktop
packages: [luma-setup, luma-shell-state]
---
Summary: The login screen no longer runs your apps' background services
Details: About 20 Luma services that belong to a signed-in person also started for the login screen: app updates, background agents, and the Messages and Phone services. They now start only in your own session.
