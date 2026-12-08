# shellcheck shell=bash
# gnome Mod build hook (sourced by scripts/mods/desktop/container.sh with the tree in $P).
#
# The session's shell unit is Fedora's org.gnome.Shell@.service as the stack built it (its ExecStart already
# runs the stack's gnome-shell), under the Mod's own name, so only the luma-gnome session reaches it and
# Prairie's unit is never shadowed. The stack's desktop files start its own programs by path; on the bus the
# stack's services answer only in this session (gnome-session-env puts them in the runtime service directory).
S=$P/usr/lib/luma-mod-gnome
units=$S/share/luma-mod-gnome-stack/systemd-user
U=$P/usr/lib/systemd/user
for unit in org.gnome.Shell@.service org.gnome.Shell-disable-extensions.service; do
  [ -f "$units/$unit" ] || { echo "build-hook: the stack has no $unit"; exit 4; }
  sed -e 's/org\.gnome\.Shell@/luma-mod-gnome-shell@/g' \
      -e 's/org\.gnome\.Shell-disable-extensions\.service/luma-mod-gnome-shell-disable-extensions.service/g' \
      "$units/$unit" > "$U/$(echo "$unit" | sed 's/^org\.gnome\.Shell/luma-mod-gnome-shell/')"
done
grep -qx 'ExecStart=/usr/lib/luma-mod-gnome/bin/gnome-shell.*' "$U/luma-mod-gnome-shell@.service" ||
  { echo "build-hook: the shell unit does not run the stack's gnome-shell"; exit 4; }
! grep -q 'org\.gnome\.Shell@' "$U"/luma-mod-gnome-shell*.service || { echo "build-hook: base unit named"; exit 4; }
chmod 0644 "$U"/luma-mod-gnome-shell*.service
python3 -I - "$S" <<'PY'
import pathlib, re, sys
stack = pathlib.Path(sys.argv[1]); prefix = '/usr/lib/luma-mod-gnome'
for f in sorted((stack / 'share/applications').glob('*.desktop')):
    lines = []
    for line in f.read_text().splitlines():
        m = re.match(r'(Exec|TryExec)=(\S+)(.*)', line)
        if m and '/' not in m.group(2) and (stack / 'bin' / m.group(2)).exists():
            line = f'{m.group(1)}={prefix}/bin/{m.group(2)}{m.group(3)}'
        if line.strip() == 'DBusActivatable=true':
            continue
        lines.append(line)
    f.write_text('\n'.join(lines) + '\n')
PY
