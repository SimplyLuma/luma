---
type: fix
component: Saved passwords
packages: [luma-keyring]
---
Summary: Luma no longer asks for a saved-passwords password when you're already signed in
Details: Some phones asked for a password at every start and accepted none. They now put it right by themselves, and nothing you saved is deleted. If saved passwords are locked with a password you no longer know, Luma asks once and lets you start fresh.
