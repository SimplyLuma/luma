# reatoll device fixes

Systemd services and scripts that fix device-specific issues on the
Realme 6 Pro (SM7125, reatoll) running Luma OS.

| File | Purpose |
|------|---------|
| `luma-boot-logger.service` | Captures dmesg and journal to /var/boot-*.log on every boot |
| `luma-wifi-mac.service` | Sets permanent WiFi MAC 86:94:6f:34:ec:bc before NetworkManager |
| `luma-cal-stage.sh` | Audio calibration placeholder (AFE cal not needed on this device) |

## Background

- **Boot logger**: The systemd `%s` specifier expands to the user shell
  (/bin/bash), not seconds. Use `%%s` in ExecStart for literal %s.
- **WiFi MAC**: The DT wifi node has no `mac-address`/`nvmem-cells`.
  Without a fixed MAC, each boot gets a random address and NetworkManager
  treats it as a new network.
- **cal-stage**: Placeholder for AFE calibration. Not needed — the
  WCD937x codec reads calibration from its own efuse.
