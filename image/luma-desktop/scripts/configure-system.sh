#!/usr/bin/bash
# SPDX-License-Identifier: Apache-2.0
#
# Image build step 2: system policy. The files installed here are the ones
# scripts/vm/provision-desktop-image.sh installs on a live guest, plus the
# ADR-030 section 3 update and trust policy. Everything is a persistent
# default in /usr or /etc of the image; nothing is replayed at boot or login.

set -euo pipefail

src=/run/luma/source
rootfs=$src/image/luma-desktop/rootfs
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
profile=${LUMA_OS_PROFILE:-full}
python3 "$src/scripts/os/lib/desktop_target.py" --arch "$architecture" --profile "$profile" capabilities >/tmp/luma-desktop-capabilities.json
capability_enabled() {
  python3 -c 'import json,sys; sys.exit(0 if json.load(open("/tmp/luma-desktop-capabilities.json"))["capabilities"][sys.argv[1]] else 1)' "$1"
}

fail() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

# Desktop defaults and account policy (as provision-desktop-image.sh).
install -D -m 0644 "$src/config/desktop/dconf/profile/user" /etc/dconf/profile/user
install -D -m 0644 "$src/config/desktop/dconf/db/luma.d/00-luma-desktop" /etc/dconf/db/luma.d/00-luma-desktop
install -D -m 0644 "$src/config/desktop/dconf/db/gdm.d/00-prairie-login" /etc/dconf/db/gdm.d/00-prairie-login
install -D -m 0644 "$src/config/desktop/useradd" /etc/default/useradd
# A local policy rebuild loses the /var/home home contexts under HOME=/home: put them back at boot.
install -D -m 0755 "$src/config/desktop/luma-selinux-homedirs" /usr/libexec/luma-selinux-homedirs
install -D -m 0644 "$src/config/desktop/luma-selinux-homedirs.service" \
  /usr/lib/systemd/system/luma-selinux-homedirs.service
install -D -m 0644 "$src/config/desktop/luma-selinux-run.conf" /usr/lib/tmpfiles.d/luma-selinux-run.conf
# An enrolled finger signs in: authselect's with-fingerprint, from the first finger on.
install -D -m 0755 "$src/config/desktop/luma-fingerprint-sign-in" /usr/libexec/luma-fingerprint-sign-in
install -D -m 0644 -t /usr/lib/systemd/system "$src/config/desktop/luma-fingerprint-sign-in.service" \
  "$src/config/desktop/luma-fingerprint-sign-in.path"
install -D -m 0644 "$src/config/desktop/gtk-3.0/settings.ini" /etc/gtk-3.0/settings.ini
install -D -m 0644 "$src/config/desktop/gtk-4.0/settings.ini" /etc/gtk-4.0/settings.ini
install -D -m 0644 "$src/config/boot/plymouthd.conf" /etc/plymouth/plymouthd.conf
install -D -m 0644 "$src/config/desktop/fprintd-no-idle-exit.conf" \
  /etc/systemd/system/fprintd.service.d/10-luma-no-idle-exit.conf
dconf update
# A system locale from the start. A disk image (ARM phones and boards) never
# passes through an installer, so until first-boot setup applies the person's
# choice (localed rewrites this file) it ran on C.UTF-8: no region, money as
# "20.00$". English (US) until then; an installer or setup replaces it.
[ -s /etc/locale.conf ] || printf 'LANG=en_US.UTF-8\n' >/etc/locale.conf

# Device-neutral modem policy: dbus-broker may receive ModemManager's eSIM
# profile transport (luma-esim-broker). It is compiled into the image policy
# here so that no package script changes the policy when a phone layers its
# device packages.
# luma_journal lets the services Fedora allows only a kernel_t journal socket
# log when PID 1 labels the socket itself (a phone's busybox initramfs).
# luma_tuned runs bootc from TuneD in bootc's own domain (install_t); luma_snapd
# grants what snapd needs to install a snap. A fresh install logs no denial.
# luma_wine labels Wine's WoW64 tree as Fedora labels Wine's own, so 32-bit
# Windows programs can relocate their code on the /usr overlay. luma_lastlog lets
# SQLite sync the folder of the last sign-ins.
# The rebuild regenerates the home-directory contexts from useradd's HOME; give
# it /var/home so the image ships /var/home rules (luma-selinux-homedirs repairs
# the same thing at boot for later local rebuilds).
sed -i 's|^HOME=.*|HOME=/var/home|' /etc/default/useradd
semodule -i "$src/config/desktop/selinux/luma_esim.cil" "$src/config/desktop/selinux/luma_journal.cil" \
  "$src/config/desktop/selinux/luma_tuned.cil" "$src/config/desktop/selinux/luma_snapd.cil" \
  "$src/config/desktop/selinux/luma_wine.cil" "$src/config/desktop/selinux/luma_lastlog.cil"
install -D -m 0644 "$src/config/desktop/useradd" /etc/default/useradd
grep -q '^/var/home' /etc/selinux/targeted/contexts/files/file_contexts.homedirs ||
  fail 'the policy rebuild lost the /var/home home-directory contexts'

# Update and trust policy (ADR-030 sections 3 and 5). The image files are the
# reviewed copies under image/luma-desktop/rootfs.
(cd "$rootfs" && find . -type f -print0) | while IFS= read -r -d '' file; do
  file=${file#./}
  mode=0644
  [ -x "$rootfs/$file" ] && mode=0755
  install -D -m "$mode" "$rootfs/$file" "/$file"
done

install -D -m 0644 /tmp/luma-desktop-capabilities.json /usr/share/luma/desktop-capabilities.json
install -D -m 0644 "$src/config/os/desktop-profiles.json" /usr/share/luma/desktop-profiles.json

# Retain the selected build contract for diagnostics. The update service uses
# its machine architecture to select refs and verifies graph architecture.
python3 "$src/scripts/os/lib/desktop_target.py" \
  --arch "$architecture" --profile "$profile" contract >/tmp/luma-target-contract
install -D -m 0644 /tmp/luma-target-contract /usr/share/luma/os-build-contract.env
# New installs use an architecture-qualified graph. The signer retains the
# legacy x86 alias for existing installs; signature/architecture checks stay on.
python3 - "$src" "$architecture" "$profile" <<'PYGRAPH'
import configparser, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / 'scripts/os/lib'))
from desktop_target import contract
values = contract(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
path = Path('/usr/lib/luma/update.conf')
if not path.is_file():
    raise SystemExit('The update policy package has no vendor configuration')
config = configparser.ConfigParser(interpolation=None)
config.read(path)
base = values['LUMA_OS_PUBLIC_BASE_URL'].removesuffix('/os')
config['update']['graph_url'] = base + '/' + values['LUMA_OS_GRAPH_PREFIX'] + '/{channel}.json'
with path.open('w') as stream:
    config.write(stream)
PYGRAPH


# The OS carries the inventory of its signed offline app bundles. The bundles
# are the app-baseline data commit beside the OS commit (export-ostree.sh), on
# the installer medium and in device images: a computer reads them once, so no
# update carries them. Flatpak deploys missing apps into persistent /var at
# first handoff; later OS updates and rollbacks preserve independent app
# updates and deliberate removals.
baseline=/run/luma/app-baseline
: "${LUMA_APP_BASELINE_SHA256:?The declared signed app baseline is required}"
python3 "$src/scripts/os/lib/app_baseline.py" "$baseline" \
  --shipping "$src/config/os/first-party-app-baseline.json" >/tmp/luma-app-input.json
[ "$(sha256sum "$baseline/manifest.json" | awk '{print $1}')" = "$LUMA_APP_BASELINE_SHA256" ] ||
  fail 'the declared application baseline changed'
install -d -m 0755 /usr/share/luma/app-baseline
for input in "$baseline"/*; do
  case "$input" in *.flatpak) continue ;; esac
  install -m 0644 "$input" "/usr/share/luma/app-baseline/$(basename "$input")"
done
python3 "$src/scripts/os/lib/app_baseline.py" /usr/share/luma/app-baseline --inventory-only \
  --shipping "$src/config/os/first-party-app-baseline.json" >/tmp/luma-app-installed-input.json
cmp /tmp/luma-app-input.json /tmp/luma-app-installed-input.json || fail 'the composed application baseline differs'
install -m 0644 "$baseline/roles.json" /usr/share/luma/first-party-app-roles.json
systemctl enable luma-app-baseline.service
systemctl enable luma-phone-sleep.service
# The helper uses luma-mods' repository functions: prove it loads here.
# It ends with status 1 after its usage line, so it can't start a pipe here.
usage=$(/usr/libexec/luma-app-baseline-bundles --help 2>&1 || true)
grep -Fq 'prepare|fetch|cleanup' <<<"$usage" || fail "luma-app-baseline-bundles does not run: $usage"
systemctl enable luma-selinux-homedirs.service
systemctl enable luma-fingerprint-sign-in.service luma-fingerprint-sign-in.path

# The Luma OS Release public key (the only key the luma remote trusts) and the
# update-graph public key luma-update verifies the graph with.
install -d -m 0755 /etc/pki/ostree /usr/share/luma/update
gpg --batch --quiet --no-options --homedir /tmp --dearmor \
  <"$src/config/os/keys/luma-os-release.asc" >/etc/pki/ostree/luma-release.gpg
chmod 0644 /etc/pki/ostree/luma-release.gpg
install -m 0644 "$src/config/os/keys/luma-update-graph.pub" /usr/share/luma/update/luma-update-graph.pub

expected_fpr=$(sed -n 's/^LUMA_OS_RELEASE_KEY_FINGERPRINT=//p' "$src/config/os/release.env")
actual_fpr=$(gpg --batch --no-options --homedir /tmp --with-colons --show-keys \
  /etc/pki/ostree/luma-release.gpg | awk -F: '$1 == "fpr" { print $10; exit }')
[ "$actual_fpr" = "$expected_fpr" ] ||
  fail "shipped release key $actual_fpr does not match the contract $expected_fpr"
rm -rf /tmp/pubring.* /tmp/trustdb.gpg /tmp/public-keys.d

# The remote's repository URL lives in a root-only mirror list.
chmod 0600 /etc/luma/update-mirrorlist
chown root:root /etc/luma/update-mirrorlist
grep -Fxq 'url=mirrorlist=file:///etc/luma/update-mirrorlist' /etc/ostree/remotes.d/luma.conf ||
  fail 'the luma remote does not read its URL from /etc/luma/update-mirrorlist'
chmod 0644 /etc/ostree/remotes.d/luma.conf

# No Fedora OSTree remotes. The base image ships none; an installed Fedora
# system gets them from the installer, which Luma's installer does not add.
for remote in /etc/ostree/remotes.d/*.conf; do
  [ "$remote" = /etc/ostree/remotes.d/luma.conf ] ||
    fail "unexpected OSTree remote definition in the image: $remote"
done

# Firmware comes from LVFS stable releases only (depot_firmware.py): the stable
# remote on, the testing and embargo remotes off, whatever fwupd ships by default.
for name in lvfs-testing lvfs-embargo; do
  conf=/etc/fwupd/remotes.d/$name.conf
  [ ! -f "$conf" ] || sed -i 's/^Enabled=.*/Enabled=false/' "$conf"
done
[ -f /etc/fwupd/remotes.d/lvfs.conf ] && sed -i 's/^Enabled=.*/Enabled=true/' /etc/fwupd/remotes.d/lvfs.conf ||
  fail 'fwupd has no LVFS stable remote at /etc/fwupd/remotes.d/lvfs.conf'
for conf in /etc/fwupd/remotes.d/*.conf; do
  case "$(basename "$conf")" in lvfs.conf|vendor-directory.conf) continue ;; esac
  ! grep -qx 'Enabled=true' "$conf" || fail "firmware remote $(basename "$conf" .conf) must stay off (LVFS stable only)"
done

# Service policy through presets, applied now so the image's /etc matches.
systemctl preset flatpak-add-fedora-repos.service rpm-ostreed-automatic.timer
if capability_enabled android_apps; then
  systemctl preset waydroid-container.service
fi
if systemctl is-enabled --quiet waydroid-container.service; then
  fail 'unused Android support would start at boot'
fi
for unit in greenboot-healthcheck.service greenboot-set-rollback-trigger.service; do
  [ -f "/usr/lib/systemd/system/$unit" ] || fail "greenboot unit is missing: $unit"
done
systemctl preset greenboot-healthcheck.service greenboot-set-rollback-trigger.service
systemctl is-enabled --quiet greenboot-healthcheck.service ||
  fail 'greenboot health check is not enabled'
if systemctl is-enabled --quiet flatpak-add-fedora-repos.service; then
  fail 'the Fedora OCI Flatpak remote would still be added at boot'
fi
# Fedora's units for the manual page index and the software catalogue cache ran
# at every start; their timers start them once per release, after the login.
for name in fedora-atomic-desktop-mandb-update fedora-atomic-desktop-appstream-cache-refresh; do
  [ -f "/usr/lib/systemd/system/$name.service" ] || fail "the base image has no $name.service any more: drop its timer"
  systemctl disable "$name.service"
  systemctl enable "$name.timer"
done
# Luma's checks enforce only on trial boots through luma-update's helper, and
# luma-update ships the luma-updated check itself.
[ -r /usr/lib/luma-update/luma-greenboot-common.sh ] ||
  fail 'luma-update trial-boot helper is missing; the image checks would restart healthy machines'
[ -x /usr/lib/greenboot/check/required.d/43-luma-updated.sh ] ||
  fail 'luma-update greenboot check is missing'
if rpm -q greenboot-default-health-checks >/dev/null 2>&1; then
  fail 'greenboot-default-health-checks would roll back machines that boot offline'
fi

# Boot counting. Installs use bootupd's static GRUB configuration, which
# grub2-mkconfig's boot counter never reaches; greenboot ships its own static
# snippet for exactly this. Refuse an image without it: a failed boot would
# never fall back.
grep -qs 'boot_counter' /usr/lib/bootupd/grub2-static/configs.d/08_greenboot.cfg ||
  fail 'greenboot boot counting is missing from the static GRUB configuration'

# Classic snaps (snap install --classic code) need /snap. rpm-ostree refuses a
# top-level path inside a package, but the image may carry one the same way it
# carries /home -> var/home; snapd's own state stays below /var/lib/snapd
# (ADR-017, ADR-038).
if [ -e /snap ] && [ ! -L /snap ]; then
  fail '/snap exists in the base image and is not a link'
fi
ln -sfn var/lib/snapd/snap /snap
[ "$(readlink /snap)" = var/lib/snapd/snap ] || fail '/snap does not lead to /var/lib/snapd/snap'

# luma-install-commands (ADR-038): dnf and yum lead to its front end and
# Flathub is an unfiltered static system remote.
if rpm -q luma-install-commands >/dev/null 2>&1; then
  for command in dnf yum; do
    [ "$(readlink -f /usr/bin/$command)" = /usr/libexec/luma-install-commands/dnf ] ||
      fail "$command does not lead to the Luma front end"
  done
  [ -f /usr/share/flatpak/remotes.d/flathub.flatpakrepo ] || fail 'the Flathub remote definition is missing'
  if grep -q '^Filter=' /usr/share/flatpak/remotes.d/flathub.flatpakrepo; then
    fail 'the Flathub remote is filtered'
  fi
fi

# Depot's Luma app source is a system-wide Flatpak remote out of the box, like
# Flathub: the descriptor served at dl.simplyluma.com/luma.flatpakrepo (Luma
# Depot signing key inside), applied by flatpak as a static remote.
install -D -m 0644 "$src/config/os/flatpak/luma.flatpakrepo" /usr/share/flatpak/remotes.d/luma.flatpakrepo
grep -Fxq 'Url=https://dl.simplyluma.com/repo/' /usr/share/flatpak/remotes.d/luma.flatpakrepo &&
  grep -q '^GPGKey=' /usr/share/flatpak/remotes.d/luma.flatpakrepo ||
  fail 'the Luma Flatpak remote definition is missing its URL or signing key'

# The signed browser owns the canonical launcher/window identity on Luma OS.
# Standalone native deployments retain their existing visible alias. Only
# composed unlocked defaults change; personal favorites are never rewritten.
if rpm -q viola-browser-stable >/dev/null 2>&1; then
  viola_desktops=$(python3 "$src/scripts/os/lib/viola_desktop_policy.py") ||
    fail 'Viola launcher ownership could not be composed'
  while IFS= read -r desktop; do
    desktop-file-validate "$desktop" || fail "the Viola desktop override does not validate: $desktop"
  done <<<"$viola_desktops"
  dconf update
fi

# A first-party app that is not installed has no launcher: the one in /usr
# exists only while the app's Flatpak does.
first_party_desktops=$(python3 "$src/scripts/os/lib/first_party_launchers.py") ||
  fail 'the launchers of the first-party apps could not be composed'
[ -n "$first_party_desktops" ] || fail 'no launcher of a first-party app was found'
while IFS= read -r desktop; do
  desktop-file-validate "$desktop" || fail "the launcher does not validate: $desktop"
done <<<"$first_party_desktops"

# Fedora never replaces Luma. Every package installed from the Luma pin list
# (config/desktop/packages.txt) is recorded in /usr/share/luma/luma-owned-packages.txt
# and excluded (excludepkgs) from every repository the image defines, so a
# layered install through dnf or rpm-ostree resolves those names only to the
# image's own builds; luma-install-commands refuses to replace them from any
# other source. tests/os/gate/fedora-cannot-replace-luma.sh checks both.
# A built-in Mod's data package is pinned but never installed (it becomes the
# Mod's OSTree data ref); its name stays Luma-owned.
mod_data_names=$(python3 - "$src" <<'PYMODDATA'
import json, sys
from pathlib import Path
for path in sorted(Path(sys.argv[1], 'config/mods').glob('*/mod.json')):
    for data in json.loads(path.read_text()).get('data', []):
        print(data['package'])
PYMODDATA
)
mapfile -t owned < <(
  python3 "$src/scripts/os/lib/desktop_target.py" --arch "$architecture" --profile "$profile" pins |
    while read -r nevra; do
      # rpm -q prints "package X is not installed" on stdout: only a success names a package.
      name=$(rpm -q --qf '%{NAME}\n' "$nevra" 2>/dev/null) && { echo "$name"; continue; }
      data_name=
      for name in $mod_data_names; do
        [[ $nevra == "$name"-[0-9]* ]] && data_name=$name
      done
      if [ -n "$data_name" ]; then echo "$data_name"; else echo "MISSING:$nevra"; fi
    done | sort -u
)
[ "${#owned[@]}" -gt 0 ] || fail 'no Luma-owned packages found'
for name in "${owned[@]}"; do
  case $name in MISSING:*) fail "pinned package is not installed: ${name#MISSING:}" ;; esac
done
install -d -m 0755 /usr/share/luma
printf '%s\n' "${owned[@]}" >/usr/share/luma/luma-owned-packages.txt
chmod 0644 /usr/share/luma/luma-owned-packages.txt
exclude_list=$(IFS=,; printf '%s' "${owned[*]}")
shopt -s nullglob
repo_files=(/etc/yum.repos.d/*.repo)
shopt -u nullglob
[ "${#repo_files[@]}" -gt 0 ] || fail 'the image defines no package repositories'
for repo_file in "${repo_files[@]}"; do
  python3 - "$repo_file" "$exclude_list" <<'PY' || fail "cannot exclude Luma packages from $repo_file"
import re, sys
path, names = sys.argv[1], sys.argv[2]
lines = open(path).read().splitlines()
out, sections = [], 0
for line in lines:
    if re.match(r"\s*(excludepkgs|exclude)\s*=", line):
        sys.exit("%s already sets %s" % (path, line.split("=")[0].strip()))
    out.append(line)
    if re.match(r"\s*\[[^\]]+\]\s*$", line):
        out.append("# Luma: packages the Luma image owns never come from this repository")
        out.append("excludepkgs=" + names)
        sections += 1
if sections == 0:
    sys.exit("%s defines no repository" % path)
open(path, "w").write("\n".join(out) + "\n")
PY
done

# The Windows environment for exactly the Wine in this image; to the one luma-wine
# brings on ARM only its short inf is added. Without it the first Windows program
# of every account waits up to a minute while its registry is computed or all of
# Wine is read, so an image without it is not finished.
if [ -x /usr/bin/wine ] && [ -x /usr/bin/luma-relay ]; then
  timeout -k 10 600 luma-relay ready-made || timeout -k 10 600 luma-relay ready-made ||
    fail 'the Windows environment could not be made'
  [ -s /usr/share/luma-relay/windows-template/system.reg ] &&
    [ -s /usr/share/luma-relay/windows-template/.luma-wine.inf ] || fail 'the Windows environment is missing'
fi

printf 'System policy step complete\n'
