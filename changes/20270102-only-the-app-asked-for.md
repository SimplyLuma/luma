---
type: fix
component: Apps
packages: [luma-install-commands]
---
Summary: Install commands get the app you asked for
Details: `sudo apt install` with the name of another edition of an app could install the regular edition instead and call it done. It installs nothing now and tells you what Depot has.
