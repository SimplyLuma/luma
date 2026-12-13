---
type: fix
component: Apps
packages: [luma-application-installer]
---
Summary: AppImage and .deb apps open the file you double-click
Details: Files handed over by their /home path opened as "no such file" in AppImage apps and in .deb apps that run in a container. The path now leads to the same folder inside the app. Older controllers' joystick devices can be opened as well.
