const name = w => w.caption.replace(/ <\d+>$/, '');
let focus = null;
function put(first) {
const left = workspace.stackingOrder.filter(w => w.normalWindow && !w.skipTaskbar), pairs = []; for (const r of rows) r.done = false;
for (const same of [(w, r) => w.desktopFileName === r[0] && name(w) === r[1], (w, r) => w.desktopFileName === r[0]])
    for (const r of rows) { if (r.done) continue; const i = left.findIndex(w => same(w, r)); if (i >= 0) { r.done = true; pairs.push([left.splice(i, 1)[0], r]); } }
pairs.sort((a, b) => a[1][10] - b[1][10]);
for (const [w, r] of pairs) {
    const [x, y, W, H, max, min, fs, ws] = r.slice(2, 10).map(Number), g = w.frameGeometry, s = workspace.screenAt({x: x + (W || g.width) / 2, y: y + (H || g.height) / 2}) ?? w.output, a = workspace.clientArea(KWin.PlacementArea, s, workspace.currentDesktop), k = (v, lo, hi) => Math.max(lo, Math.min(v, hi));
    if (r[2] === '') { if (r[11] === '1') focus = w; continue; } // no place is known, it only gets the keyboard
    if (ws > 0 && workspace.desktops[ws]) w.desktops = [workspace.desktops[ws]];
    if (w.output !== s) workspace.sendClientToScreen(w, s); // the screen it was on
    if (!max && !fs) { w.setMaximize(false, false); const cw = Math.min(W || g.width, a.width), ch = Math.min(H || g.height, a.height); w.frameGeometry = {x: k(x, a.x, a.x + a.width - cw), y: k(y, a.y, a.y + a.height - ch), width: cw, height: ch}; }
    else if (fs) w.fullScreen = true; else w.setMaximize(!!(max & 1), !!(max & 2));
    w.minimized = !!min; if (!min && first) workspace.raiseWindow(w);
    if (r[11] === '1') focus = w;
}
}
put(true);
// a window nobody knew before the change asks something, for a password maybe: it keeps the keyboard; not the desktop's own that only come up now
const asks = w => w && (w.normalWindow || w.dialog) && !w.specialWindow && w.desktopFileName !== 'org.kde.plasmashell' && w.resourceClass !== 'plasmashell' && rows.every(r => r[2] !== '') && !rows.some(r => r[0] === w.desktopFileName);
const mine = () => { if (focus && workspace.activeWindow !== focus && !asks(workspace.activeWindow) && workspace.stackingOrder.includes(focus)) workspace.activeWindow = focus; };
mine();
// a window that came late, or left its maximized state only now
let turns = 0; const again = new QTimer(); again.interval = 70; again.timeout.connect(() => { if (++turns < 7) put(false); mine(); if (turns > 40) again.stop(); }); again.start();
workspace.windowActivated.connect(mine); // until the change is over and this script is taken out
