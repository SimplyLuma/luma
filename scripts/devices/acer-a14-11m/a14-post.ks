
# Acer Aspire 14 AI (A14-11M). The generic ARM commit above was pulled and
# verified against the Luma OS Release key. On the A14-11M it is followed by
# the A14-11M commit this medium carries (/luma-a14-11m): the same tree with
# kernel-acer-a14-11m (kernel, device tree, initramfs), applied as an offline
# static delta from that verified commit and deployed as the default entry.
# On the first boots luma-a14-11m-join.timer moves it onto the generic nightly
# with the kernel as an rpm-ostree override from the local device repository.
%post --nochroot --erroronfail --interpreter=/usr/bin/bash
set -euo pipefail
log() { echo "atlas-a14-11m: $*"; }
compat=$( (tr '\0' '\n' < /proc/device-tree/compatible) 2>/dev/null || true)
if ! grep -qx 'acer,aspire-a14-11m' <<<"$compat" && ! grep -qw 'luma.a14=force' /proc/cmdline; then
    log "not an Acer Aspire 14 AI (A14-11M); nothing to do"
    exit 0
fi
PHYS=/mnt/sysimage
volid=$(sed -n 's/^volid=//p' /usr/share/luma-installer-atlas/media.env)
M=
for c in /run/install/repo /run/install/source /run/initramfs/live; do
    if [ -s "$c/luma-a14-11m/DERIVED-COMMIT" ]; then M=$c; break; fi
done
if [ -z "$M" ]; then
    mkdir -p /run/install/a14-medium
    mount -o ro "/dev/disk/by-label/$volid" /run/install/a14-medium
    M=/run/install/a14-medium
fi
A=$M/luma-a14-11m
N=$(cat "$A/DERIVED-COMMIT"); BASE=$(cat "$A/BASE-COMMIT"); K=$(cat "$A/KERNEL-RELEASE")
log "medium $M, base $BASE, A14-11M commit $N, kernel $K"
(cd "$A" && sha256sum -c --quiet SHA256SUMS)
repo=$PHYS/ostree/repo
ostree --repo="$repo" show "$BASE" >/dev/null
ostree --repo="$repo" static-delta apply-offline "$A/a14-11m.delta"
ostree --repo="$repo" ls "$N" "/usr/lib/modules/$K/devicetree" "/usr/lib/modules/$K/initramfs.img" "/usr/lib/modules/$K/vmlinuz" >/dev/null
printf '[origin]\nrefspec=luma:luma/1/aarch64/acer-a14-11m/local\n' > /run/luma-a14-11m.origin
ostree admin deploy --sysroot="$PHYS" --os=luma --origin-file=/run/luma-a14-11m.origin "$N"
for karg in firmware_class.path=/etc/luma/device-firmware systemd.tpm2_wait=0; do
    ostree admin instutil set-kargs --sysroot="$PHYS" --merge --append="$karg"
done
D=$(ls -d "$PHYS/ostree/deploy/luma/deploy/$N".*[0-9] | head -n 1)
[ -d "$D/etc" ] || { log "new deployment not found"; exit 1; }
# Owner firmware, copied from this laptop's Windows partition by the %pre.
mkdir -p "$D/etc/luma/device-firmware"
if [ -d /run/luma-a14-11m-firmware ]; then
    cp -a /run/luma-a14-11m-firmware/. "$D/etc/luma/device-firmware/"
    log "firmware from Windows: $(cd /run/luma-a14-11m-firmware && find . -type f | sort | tr '\n' ' ')"
else
    log "no firmware copied from Windows; luma-acer-a14-firmware retries on the installed system"
fi
# kernel-acer-a14-11m as a local device repository, for the move onto the
# generic image (luma-a14-11m-join) and every later OS update's override.
V=$PHYS/ostree/deploy/luma/var
mkdir -p "$V/lib/luma/device-repo"
rm -rf "$V/lib/luma/device-repo/acer-a14-11m"
cp -a "$A/device-repo" "$V/lib/luma/device-repo/acer-a14-11m"
cp "$A/luma-acer-a14-11m.repo" "$D/etc/yum.repos.d/luma-acer-a14-11m.repo"
chmod 0644 "$D/etc/yum.repos.d/luma-acer-a14-11m.repo"
# No install(1) in the installer environment.
mkdir -p "$D/etc/pki/rpm-gpg"
cp "$A/RPM-GPG-KEY-luma-os-release" "$D/etc/pki/rpm-gpg/"
chmod 0644 "$D/etc/pki/rpm-gpg/RPM-GPG-KEY-luma-os-release"
# Labels from the deployment's own policy (/etc written by Anaconda and the
# copies above would otherwise keep etc_t / iso9660_t).
mount --bind "$V" "$D/var"
if chroot "$D" /usr/sbin/setfiles -F /etc/selinux/targeted/contexts/files/file_contexts /etc /var/lib/luma; then
    log "labelled /etc and /var/lib/luma"
else
    log "WARNING: setfiles failed"
fi
umount "$D/var"
# Insyde firmware on Acer's Snapdragon laptops is reported to start only boot
# entries that carry the optional data "RC" (Swift Go 14 owner report). Add a
# copy of the installer's entry with it, first in BootOrder; the installer's
# own entry stays second.
if command -v efibootmgr >/dev/null && mountpoint -q "$PHYS/boot/efi"; then
    esp=$(findmnt -no SOURCE "$PHYS/boot/efi" | head -n1)
    disk=/dev/$(lsblk -no PKNAME "$esp" | head -n1); part=$(lsblk -no PARTN "$esp" | head -n1)
    first=$(efibootmgr | sed -n 's/^BootOrder: \([0-9A-Fa-f]*\).*/\1/p')
    # efibootmgr < 18 prints File(\path), 18 prints HD(...)/\path.
    line=$(efibootmgr -v | grep "^Boot$first[* ]" | head -n1)
    loader=$(printf '%s\n' "$line" | sed -n -e 's/.*File(\([^)]*\)).*/\1/p' -e t -e 's/.*)\/\(\\[^[:space:]]*\)$/\1/p')
    label=$(efibootmgr | sed -n "s/^Boot$first[* ] \(.*\)/\1/p" | sed 's/\t.*//' | head -n1)
    lpath=$PHYS/boot/efi$(printf '%s' "$loader" | tr '\\' /)
    if [ -n "$first" ] && [ -n "$part" ] && printf '%s' "$loader" | grep -qiE '\\(shim|grub)aa64\.efi$' && [ -f "$lpath" ]; then
        printf 'RC' > /tmp/luma-rc.bin
        efibootmgr -q -c -d "$disk" -p "$part" -L "${label:-Luma}" -l "$loader" -@ /tmp/luma-rc.bin \
            && log "boot entry with RC data added for $loader" || log "WARNING: could not add the RC boot entry"
    else
        log "installer boot entry not first or not Luma's (BootOrder '$first', loader '$loader'); RC entry not added"
    fi
    efibootmgr -v || true
fi
ostree admin status --sysroot="$PHYS"
grep -l "^devicetree .*devicetree-$K" "$PHYS"/boot/loader/entries/*.conf >/dev/null || { log "no devicetree line in the A14-11M boot entry"; exit 1; }
grep -h "^options" "$PHYS"/boot/loader/entries/*.conf
/usr/libexec/luma/luma-a14-support-log install-ok || true
log "A14-11M deployment ready: $N with $K"
%end

%onerror --interpreter=/usr/bin/bash
/usr/libexec/luma/luma-a14-support-log install-failed || true
%end
