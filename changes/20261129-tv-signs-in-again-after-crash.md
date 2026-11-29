---
type: fix
component: Desktop
packages: [gdm]
---
Summary: A crash no longer leaves an automatic sign-in at the login screen
Details: With automatic sign-in on, for example on a TV, a desktop crash used to leave the login screen until someone signed in. Luma now signs in again by itself, and shows the login screen only if the desktop crashes repeatedly right after signing in.
