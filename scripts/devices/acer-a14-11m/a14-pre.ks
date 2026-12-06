
# Acer Aspire 14 AI (A14-11M): copy the owner's board firmware (DSPs, GPU zap
# shader, Wi-Fi board data) from this laptop's Windows partition before any
# disk is changed; the %post below puts it into the installed system.
%pre --interpreter=/usr/bin/bash
exec >>/tmp/luma-a14-11m.log 2>&1
{ tr '\0' '\n' </proc/device-tree/compatible 2>/dev/null | grep -qx 'acer,aspire-a14-11m'; } || grep -qw 'luma.a14=force' /proc/cmdline || exit 0
echo "a14-pre: $(date -u +%FT%TZ) product=$(cat /sys/class/dmi/id/product_name 2>/dev/null) bios=$(cat /sys/class/dmi/id/bios_version 2>/dev/null)"
grep -qi 'A14-11M' /sys/class/dmi/id/product_name 2>/dev/null || echo "a14-pre: WARNING: this computer does not report itself as an Aspire A14-11M"
modprobe ntfs3 || true
udevadm settle --timeout=30 || true
for _ in $(seq 30); do ls /dev/nvme*n1 >/dev/null 2>&1 && break; sleep 1; done
/usr/libexec/luma/luma-acer-a14-firmware --dest /run/luma-a14-11m-firmware || echo "a14-pre: firmware copy exit $?"
exit 0
%end
