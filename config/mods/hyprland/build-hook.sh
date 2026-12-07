# shellcheck shell=bash
# hyprland Mod build hook (sourced by scripts/mods/desktop/container.sh with the tree in $P).
#
# Luma's default hyprland.lua is Hyprland's own example config (the package's /usr/share/hypr/hyprland.lua)
# with Luma's apps in its program slots and Luma's autostart appended; the build stops when an anchor it
# edits is gone, so a new Hyprland's example is never half-applied.
hypr_example=$P/usr/share/hypr/hyprland.lua
hypr_default=$P$MOD/defaults/hypr/hyprland.lua
[ -f "$hypr_example" ] || { echo "build-hook: no $hypr_example"; exit 4; }
hypr_set() {  # LINE REPLACEMENT: exactly one line of the example
  [ "$(grep -cxF "$1" "$hypr_default")" = 1 ] || { echo "build-hook: example line not found once: $1"; exit 4; }
  python3 -I -c 'import sys; p, a, b = sys.argv[1:]; s = open(p).read(); open(p, "w").write(s.replace(a + "\n", b + "\n", 1))' \
    "$hypr_default" "$1" "$2"
}
{
  echo '-- hyprland Mod: Luma'"'"'s default Hyprland config. It is Hyprland'"'"'s own example (/usr/share/hypr/hyprland.lua)'
  echo '-- with Luma'"'"'s Terminal, Files and autostart. Yours wins: ~/.config/hypr/hyprland.lua replaces it whole; to'
  echo '-- start from this one, begin yours with'
  echo '--   dofile("/usr/share/luma/mods/hyprland/defaults/hypr/hyprland.lua")'
  echo '-- and change what you like below that line.'
  echo
  cat "$hypr_example"
} > "$hypr_default"
hypr_set 'local terminal    = "kitty"' 'local terminal    = "gtk-launch org.projectluma.Terminal"'
hypr_set 'local fileManager = "dolphin"' 'local fileManager = "gtk-launch org.gnome.Nautilus"'
grep -qxF 'local menu        = "hyprlauncher"' "$hypr_default" || { echo "build-hook: example menu is not hyprlauncher"; exit 4; }
grep -qxF 'local mainMod = "SUPER" -- Sets "Windows" key as main modifier' "$hypr_default" ||
  { echo "build-hook: example has no mainMod"; exit 4; }
cat >> "$hypr_default" <<'LUA'


--------------
---- LUMA ----
--------------

-- The bar and the wallpaper (their configs: ~/.config/waybar, ~/.config/hypr/hyprpaper.conf, else Luma's).
-- Notifications (mako), the idle daemon and lock screen (hypridle, hyprlock), the polkit agent and Luma's
-- agents start with the session (hyprland-session.target), whatever this file says.
hl.on("hyprland.start", function ()
    hl.exec_cmd("/usr/libexec/luma-mod-hyprland/waybar")
    hl.exec_cmd("hyprpaper")
end)

-- Lock the session (hyprlock, through logind: loginctl lock-session).
hl.bind(mainMod .. " + L", hl.dsp.exec_cmd("loginctl lock-session"))
LUA
chmod 0644 "$hypr_default"

# Hyprland's CMake installs its session target under ${CMAKE_INSTALL_LIBDIR} (/usr/lib64/systemd/user), which
# the user manager never reads, so `systemctl --user start hyprland-session.target` (Compositor.cpp) found no
# unit: no idle/lock, notifications, polkit agent, autostart or graphical-session.target. User units live in
# /usr/lib/systemd/user.
if [ -f "$P/usr/lib64/systemd/user/hyprland-session.target" ]; then
  mkdir -p "$P/usr/lib/systemd/user"
  mv "$P/usr/lib64/systemd/user/hyprland-session.target" "$P/usr/lib/systemd/user/"
  echo "user unit hyprland-session.target: /usr/lib64/systemd/user -> /usr/lib/systemd/user (Mod)" >> "$O/units-moved.txt"
fi
[ -f "$P/usr/lib/systemd/user/hyprland-session.target" ] || { echo "build-hook: no hyprland-session.target"; exit 4; }
if [ -d "$P/usr/lib64/systemd" ]; then
  [ -z "$(find "$P/usr/lib64/systemd" ! -type d -print -quit)" ] ||
    { echo "build-hook: unexpected files under /usr/lib64/systemd:"; find "$P/usr/lib64/systemd" ! -type d; exit 4; }
  find "$P/usr/lib64/systemd" -depth -type d -empty -delete
fi

# Session plumbing on Hyprland's own session target (Hyprland starts hyprland-session.target): only in a
# Hyprland session, whatever the person's hyprland.lua starts.
hypr_wants=$P/usr/lib/systemd/user/hyprland-session.target.wants
mkdir -p "$hypr_wants"
for unit in hypridle.service hyprpolkitagent.service mako.service; do
  [ -f "$P/usr/lib/systemd/user/$unit" ] || { echo "build-hook: no user unit $unit"; exit 4; }
  ln -sfn "../$unit" "$hypr_wants/$unit"
  echo "user unit $unit: hyprland-session.target (Mod)" >> "$O/units-moved.txt"
done
