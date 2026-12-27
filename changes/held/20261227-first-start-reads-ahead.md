---
type: improvement
component: Apps
packages: [luma-developer-platform]
highlight: false
waits-for: org.projectluma.Weather
---
Summary: Luma’s apps open sooner after a restart
Details: The first time you open an app after a restart, its files have to come from the drive. An app now remembers which ones it needs and asks for all of them at once, instead of waiting for one after the other.
