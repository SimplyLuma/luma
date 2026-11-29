---
type: fix
component: Desktop
packages: [luma-audio-policy]
---
Summary: Sound plays again after a display wakes
Details: With a sleeping HDMI display as the only output, music and video audio could link into the ringtone route and stay silent until a restart. Each audio role now links back to the device when it returns.
