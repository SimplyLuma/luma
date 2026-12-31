---
type: fix
component: Saved passwords
packages: [luma-keyring]
---
Summary: Locked saved passwords ask for your password again
Details: When your saved passwords were locked and an app from Depot needed them, nothing appeared and the app waited forever. Now "Unlock your saved passwords" opens, for all apps that wait at once. If you lock the screen meanwhile, the question steps aside so you can sign in.
