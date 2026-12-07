---
type: fix
component: Mods
packages: []
highlight: false
---
Summary: Switching desktops leaves nothing of the last one running
Details: When a KDE Plasma, COSMIC or Hyprland session ends, however it ends, everything that desktop started for you stops with it. Before, a Plasma session that ended without signing out left Plasma's services running, so in the next desktop Plasma still answered its notifications, and COSMIC left its tray service running in the next Plasma session.
