---
type: fix
component: Tablet
packages: [gnome-shell, gnome-shell-common]
highlight: true
---
Summary: Apps open side by side without flashes or a returning app grid
Details: The app grid stays in its half until the second app draws, so the wallpaper no longer shows in between. An app opened from Search or a notification while the grid is shown beside another app takes that half. Going Home before choosing a second app gives the first one the whole screen again, so the grid no longer comes back beside it later. The status bar shows each app's own background, and no colour band in the app switcher.
