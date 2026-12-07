// kde-plasma Mod: KDE's default desktop and panel (org.kde.breeze.desktop's layout: Kickoff, pager, task
// manager, system tray, clock, Show Desktop). Only the task manager's launchers differ, in Plasma's own order
// (settings, software, files, browser) plus a terminal: Depot takes Discover's place, KDE's own Dolphin and
// Konsole when the person installed them from Depot, Luma's Files and Terminal otherwise.
// The build installs this file as contents/layouts/org.kde.plasma.desktop-layout.js of both Luma Breeze packages.
loadTemplate("org.kde.plasma.desktop.defaultPanel")

var desktopsArray = desktopsForActivity(currentActivity());
for (var j = 0; j < desktopsArray.length; j++) {
    desktopsArray[j].wallpaperPlugin = 'org.kde.image';
}

function pick(kde, luma) {
    return "applications:" + (applicationExists(kde) ? kde : luma);
}

var launchers = ["applications:systemsettings.desktop",
    "applications:org.projectluma.Depot.desktop",
    pick("org.kde.dolphin.desktop", "org.gnome.Nautilus.desktop"),
    pick("org.kde.konsole.desktop", "org.projectluma.Terminal.desktop"),
    "preferred://browser"];

panels().forEach(function (panel) {
    panel.widgets("org.kde.plasma.icontasks").forEach(function (tasks) {
        tasks.currentConfigGroup = ["General"];
        tasks.writeConfig("launchers", launchers);
    });
});
