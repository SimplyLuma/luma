---
type: fix
component: Luma Connect
packages: [luma-connect-sync]
highlight: false
---
Summary: An app folder that was away no longer brings old files back
Details: When an app's folder was missing or empty for a moment (a reinstall, or a disk that wasn't connected), Luma Connect could take that for deletions, and then send the folder's old files over newer ones from another device. Now that app waits until its files are back, and the newer file is used. Changes made here are no longer dropped when the connection is lost while they are combined with another device's, and an update that is interrupted keeps the app's sign-ins.
