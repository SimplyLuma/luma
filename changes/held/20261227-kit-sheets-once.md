---
type: improvement
component: Apps
packages: [luma-developer-platform]
highlight: false
waits-for: org.projectluma.Weather
---
Summary: Luma’s apps read their look once
Details: Each app read its look from the drive more often than needed at every start. It now reads each part once.
