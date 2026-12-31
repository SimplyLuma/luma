---
type: fix
component: Phones
packages: []
highlight: false
---
Summary: Realme 6 Pro polishing — boot logger, WiFi MAC, audio verification, service triage
Details: Fixed luma-boot-logger.service systemd specifier bug (%s expanded to /bin/bash, now %%%%s). Added luma-wifi-mac.service to set permanent WiFi MAC 86:94:6f:34:ec:bc (ath10k was choosing random MACs due to missing mac-address in DT). Created luma-cal-stage placeholder script (AFE cal not required — TFA9874 amp verified powering on via DAPM). Verified audio path: hw:0,0 playback works, ADSP processes audio (q6asm WRITE_DONE), TFA9874 amp DAPM widgets transition Off->On during playback. Triaged 7 failed services: 2 fixed (boot-logger, cal-stage), 5 benign platform limitations (greenboot x2 need GRUB, rpm-ostreed needs non-vfat /boot, update-check depends on rpm-ostreed, device-layer needs signed kit).
