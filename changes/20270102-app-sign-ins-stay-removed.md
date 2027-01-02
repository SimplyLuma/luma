---
type: fix
component: Sync
packages: [luma-connect-sync]
---
Summary: A changed or removed app sign-in no longer comes back
Details: After you signed in to an app again, or signed out of it, Sync could put the earlier sign-in back. It now keeps your change. When it isn't clear whether you removed a sign-in, for example after the app was installed again, Sync keeps it.
