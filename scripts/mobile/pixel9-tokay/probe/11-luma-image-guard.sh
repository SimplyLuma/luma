#!/bin/busybox ash
# Tripwire: /.luma-clobber-guard lies over the place of the kernel Image that
# the kernel used to overwrite at start (see build-tokay.sh). Log whether its
# 64 KiB pieces are still what the build put there.
g=/.luma-clobber-guard
[ -f "$g" ] && [ -f "$g.sums" ] || exit 0
i=0
bad=
while read -r want; do
	got=$(dd if="$g" bs=65536 skip="$i" count=1 2>/dev/null | sha256sum)
	[ "${got%% *}" = "$want" ] || bad="$bad $i"
	i=$((i + 1))
done < "$g.sums"
if [ -z "$bad" ] && [ "$i" -gt 0 ]; then
	echo "<6>luma-image-guard: untouched, $((i * 64)) KiB" > /dev/kmsg
else
	echo "<3>luma-image-guard: CHANGED at start, 64 KiB pieces:${bad:- none read}" > /dev/kmsg
fi
