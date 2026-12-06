# kde-plasma Mod build hook (sourced by scripts/mods/desktop/container.sh with the tree in $P): its two Breeze
# look-and-feel packages are KDE's Breeze and Breeze Dark, unchanged but for the panel layout.
for v in breeze breezedark; do
  L=$P/usr/share/plasma/look-and-feel
  [ -f "$L/org.kde.$v.desktop/metadata.json" ] || { echo "KDE's $v look-and-feel package is missing"; exit 4; }
  cp -a --update=none "$L/org.kde.$v.desktop/contents" "$L/org.projectluma.plasma.$v.desktop/"
  install -m 0644 "$CONF/panel-layout.js" "$L/org.projectluma.plasma.$v.desktop/contents/layouts/org.kde.plasma.desktop-layout.js"
done
