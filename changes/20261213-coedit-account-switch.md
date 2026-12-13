---
type: security
component: Luma Connect
packages: [luma-connect-sync]
highlight: false
---
Summary: Live editing ends when you sign out
Details: A note or a browser window with shared tabs that was open while you signed out of Luma Connect, or signed in to another account, stayed connected to the first account. What its devices typed could still arrive, and tab changes could still be sent to them. Now the connection closes at once, and nothing that was waiting is sent. The same happens when a device is removed from your account, and the devices that stay use a new key for what they type from then on.
