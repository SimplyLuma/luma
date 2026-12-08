# cinnamon Mod build hook (sourced by scripts/mods/desktop/container.sh; $P is the layer tree, $O the outputs).
# 1. GSettings overrides act on every session once the Mod's schemas are compiled with the base's: an override
#    section for a schema the Mod does not define itself (Fedora's 10_cinnamon-common sets GNOME's monospace
#    font) would change the base's defaults (rule 9). Such sections are left out and listed.
python3 -I - "$P/usr/share/glib-2.0/schemas" > "$O/overrides-dropped.txt" <<'PY'
import pathlib, re, sys
d = pathlib.Path(sys.argv[1])
own = set()
for x in d.glob("*.gschema.xml"):
    own.update(re.findall(r'<schema\b[^>]*\bid="([^"]+)"', x.read_text()))
for f in sorted(d.glob("*.override")):
    out, keep = [], True
    for line in f.read_text().splitlines(keepends=True):
        m = re.match(r"\s*\[([^\]]+)\]", line)
        if m:
            keep = m.group(1).split(":")[0] in own
            if not keep:
                print(f"{f.name}: [{m.group(1)}]")
        if keep:
            out.append(line)
    f.write_text("".join(out))
PY
# 2. The Mod's applications show in Cinnamon only: Prairie's app grid and its search stay as they are. Entries
#    already limited to some desktops (OnlyShowIn) or hidden (NoDisplay=true) are left as they are.
for f in "$P"/usr/share/applications/*.desktop; do
  [ -f "$f" ] || continue
  grep -q -E '^(OnlyShowIn=|NoDisplay=true)' "$f" && continue
  sed -i -e '/^NotShowIn=/d' -e '0,/^\[Desktop Entry\]/s//[Desktop Entry]\nOnlyShowIn=X-Cinnamon;/' "$f"
  echo "${f#"$P"}" >> "$O/apps-cinnamon-only.txt"
done
# 3. Fedora's session file names no DesktopNames: GDM sets XDG_CURRENT_DESKTOP from it, and the Mods engine reads
#    it to know the Mod's sessions. Cinnamon's own name (its cinnamon.session DesktopName).
s=$P/usr/share/xsessions/cinnamon.desktop
grep -q '^DesktopNames=' "$s" || sed -i '0,/^\[Desktop Entry\]/s//[Desktop Entry]\nDesktopNames=X-Cinnamon/' "$s"
# 4. The panel's pinned launchers are the grouped window list's own default (Fedora: Nemo, Firefox, Thunderbird,
#    GNOME Terminal; none but Nemo exist on Luma, so the panel showed Nemo alone). Same order with Luma's apps:
#    files, browser, terminal (Luma has no mail app).
python3 -I - "$P/usr/share/cinnamon/applets/grouped-window-list@cinnamon.org/settings-schema.json" <<'PY'
import json, pathlib, sys
f = pathlib.Path(sys.argv[1])
d = json.loads(f.read_text())
d["pinned-apps"]["default"] = ["nemo.desktop", "viola-browser.desktop", "org.projectluma.Terminal.desktop"]
f.write_text(json.dumps(d, indent=2) + "\n")
PY
