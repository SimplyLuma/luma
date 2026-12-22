// SPDX-License-Identifier: Apache-2.0
import {handheldOptionsCompact, homeLayout} from '../../../src/luma-shell-presentation/layout.js';
import {reconcileGrid, overlaps} from '../../../src/luma-shell-presentation/grid.js';
import {areaSurfaceInsets, readDisplayGeometry, readDisplayProfiles, selectDisplayProfile, displayProfileFromState, sameDisplayMonitor, displayExclusions, edgeInsets, statusInsets, avoidDisplayExclusions, surfaceInsets, insetBox, bottomCornerClearance} from '../../../src/luma-shell-presentation/safeAreas.js';
function assert(value, message) { if (!value) throw Error(message); }
function near(actual, expected, message) { assert(Math.abs(actual - expected) < 0.001, `${message}: ${actual} != ${expected}`); }
const layout=homeLayout(360,400,'tablet',50,{cellHeight:60});
assert(layout.iconColumns===5 && layout.otherRows===4 && layout.iconSize===44,'Titan must fit five by four with cell-sized icons');
const fold=homeLayout(404,908,'mobile',50);
assert(fold.iconColumns===5 && fold.iconSize>40,'phones fit five columns with icons sized to the cell');
assert(homeLayout(320,640,'mobile',50).iconColumns===4,'narrow screens reduce to four columns');
assert(homeLayout(280,640,'mobile',50).iconColumns===3,'very narrow screens use three columns');
assert(homeLayout(390,844,'mobile',35).otherRows>4,'tall phones use their available rows');
assert(statusInsets(null,{width:1280,height:800},44,24).left===24,'unprofiled tablet keeps its original edge');
const definitions=[{id:'weather',kind:'widget',w:2,h:2},{id:'calendar',kind:'widget',w:3,h:2},
    ...Array.from({length:35},(_,id)=>({id:String(id),kind:'app',w:1,h:1}))];
const grid=reconcileGrid(null,definitions,layout.columns,layout.otherRows);
assert(grid.pages.flat().filter(item=>item.kind==='app').every(item=>item.w===1&&item.h===1),'apps must satisfy shared state contract');
assert(grid.pages[0].length===12,'whole-cell widgets plus ten apps fill the first five-by-four page');
const old={columns:2,rows:2,pages:definitions.map(item=>[{...item,x:0,y:0,w:1,h:1}])};
const migrated=reconcileGrid(old,definitions,5,4);
assert(JSON.stringify(grid)===JSON.stringify(migrated),'resize must repack sparse old pages');
assert(JSON.stringify(reconcileGrid(grid,definitions,5,4))===JSON.stringify(grid),'same geometry keeps arranged positions');
const previous=reconcileGrid(null,definitions,4,4);
const widened=reconcileGrid(previous,definitions,5,4);
assert(widened.pages.flat().length===definitions.length,'four-to-five-column migration preserves every item');
assert(homeLayout(390,844,'mobile',35).otherRows===9,'extra columns retain ordinary-phone row spacing');
for (const [width,height,metrics] of [[320,320,{}],[360,400,{}],[390,844,{}],[360,400,{cellHeight:90}],[1280,800,{}]]) {
    const l=homeLayout(width,height,'tablet',35,metrics);
    assert(l.top+l.otherRows*l.rowHeight <= height-l.bottom+8,'grid overlaps dock');
    const g=reconcileGrid(null,definitions,l.columns,l.otherRows);
    for(const page of g.pages) for(const item of page)
        assert(!page.some(other=>other!==item&&overlaps(item,other)),'overlapping home items');
}
const profile=readDisplayGeometry(JSON.stringify({schema:1,nativeWidth:1080,nativeHeight:1200,
    cutouts:[{x:0,y:0,width:132,height:132}]}));
const monitor={width:360,height:400};
assert(statusInsets(profile,monitor,44).left===52,'corner cutout clearance');
assert(statusInsets(profile,monitor,44).right===12,'opposite edge unchanged');
const center={...profile,cutouts:[{x:480,y:0,width:120,height:120}]};
assert(statusInsets(center,monitor,44).left===12,'center cutout must not shift clock');
const target=avoidDisplayExclusions(center,monitor,{x:150,y:0,width:60,height:44});
assert(!overlaps(target,displayExclusions(center,monitor)[0]),'island must avoid centered cutout');
for(let transform=0;transform<8;transform++) for(const rect of displayExclusions({...profile,transform},monitor))
    assert(rect.x>=0 && rect.y>=0 && rect.x+rect.width<=360 && rect.y+rect.height<=400,'rotated exclusion bounds');
assert(readDisplayGeometry('{bad')===null,'invalid metadata fallback');
assert(readDisplayGeometry('{"schema":1,"nativeWidth":0,"nativeHeight":100,"cutouts":[]}')===null,'zero geometry rejected');
assert(displayExclusions(null,monitor).length===0,'unprofiled screen unchanged');
console.log('PASS compact grid density, migration, text sizing, widget spans, cutout corners/center/8 transforms');

const cornerContent = surfaceInsets(profile, monitor, {x:30,y:0,width:300,height:80},14,8);
assert(cornerContent.left === 22 && cornerContent.top === 14, 'edge banner clears corner using content only');
const centerContent = surfaceInsets(center, monitor, {x:30,y:0,width:300,height:80},14,8);
assert(centerContent.left === 14 && centerContent.top === 48, 'center cutout moves banner content down');
assert(surfaceInsets(null, monitor, {x:30,y:0,width:300,height:80},14).left === 14, 'unprofiled banner keeps its padding');

const two={schema:2,displays:[{connector:'DSI-1',nativeWidth:1080,nativeHeight:2424,cutouts:[{x:0,y:0,width:104,height:104}]},
    {connector:'DSI-2',nativeWidth:2076,nativeHeight:2152,cutouts:[{x:1980,y:0,width:96,height:96}]}]};
const profiles=readDisplayProfiles(JSON.stringify(two));
assert(profiles.length===2,'schema 2 reads every display');
assert(selectDisplayProfile(profiles,'DSI-2',true,1).cutouts[0].x===1980 &&
    selectDisplayProfile(profiles,'DSI-2',true,1).transform===1,'primary connector selects its profile and transform');
assert(selectDisplayProfile(profiles,'HDMI-1',true)===null && selectDisplayProfile(profiles,'DSI-1',true).connector==='DSI-1',
    'an unprofiled primary does not drop the other profiles');
assert(selectDisplayProfile(profiles,'DSI-1',false)===null,'external displays use normal insets');
assert(readDisplayProfiles(JSON.stringify({schema:1,nativeWidth:1080,nativeHeight:1200,cutouts:[]})).length===1,'schema 1 still reads');
assert(selectDisplayProfile(readDisplayProfiles(JSON.stringify({schema:1,nativeWidth:1080,nativeHeight:1200,cutouts:[]})),'DSI-9',true)!==null,
    'a schema 1 profile without a connector matches any built-in primary');
assert(readDisplayProfiles(JSON.stringify({schema:2,displays:[two.displays[0],two.displays[0]]}))===null,'duplicate connectors rejected');
assert(readDisplayProfiles(JSON.stringify({schema:2,displays:[{...two.displays[0],connector:undefined}]}))===null,'schema 2 requires connectors');
assert(readDisplayProfiles(JSON.stringify({schema:2,displays:[]}))===null,'empty display list rejected');
const outer={width:404,height:908};
assert(statusInsets(selectDisplayProfile(profiles,'DSI-1',true,0),outer,44).left>12,'outer corner clears the clock');
console.log('PASS multi-display profiles: schema 2, per-change selection, schema 1 compatibility');

// Realme 6 Pro: the vendor pill and the three panel-corner exclusions, at
// scale 3.0. Every rotation keeps both cameras and the rounded corners clear.
const realme = readDisplayGeometry(JSON.stringify({schema: 1, connector: 'DSI-1',
    nativeWidth: 1080, nativeHeight: 2400, cutouts: [
        {x: 0, y: 0, width: 253, height: 108},
        {x: 987, y: 0, width: 93, height: 93},
        {x: 0, y: 2307, width: 93, height: 93},
        {x: 987, y: 2307, width: 93, height: 93},
    ]}));
const rotations = [
    {transform: 0, width: 360, height: 800, pill: [0, 0, 253 / 3, 36],
        edges: [253 / 3 + 8, 39, 44, 39]},
    {transform: 1, width: 800, height: 360, pill: [764, 0, 36, 253 / 3],
        edges: [39, 44, 253 / 3 + 8, 39]},
    {transform: 2, width: 360, height: 800, pill: [827 / 3, 764, 253 / 3, 36],
        edges: [39, 360 - 827 / 3 + 8, 39, 44]},
    {transform: 3, width: 800, height: 360, pill: [0, 827 / 3, 36, 253 / 3],
        edges: [44, 39, 39, 360 - 827 / 3 + 8]},
];
for (const row of rotations) {
    const profile = {...realme, transform: row.transform};
    const monitor = {width: row.width, height: row.height};
    const pill = displayExclusions(profile, monitor)[0];
    for (const [index, key] of ['x', 'y', 'width', 'height'].entries())
        near(pill[key], row.pill[index], `transform ${row.transform} pill ${key}`);
    const edges = edgeInsets(profile, monitor);
    for (const [index, key] of ['left', 'right', 'top', 'bottom'].entries())
        near(edges[key], row.edges[index], `transform ${row.transform} ${key} inset`);
}

const landscape = {...realme, transform: 1};
const landscapeArea = {profile: landscape, monitor: {width: 800, height: 360}, offset: {x: 0, y: 0}};
const landscapeHome = homeLayout(800, 360, 'mobile', 0, {}, {}, null, landscapeArea);
assert(landscapeHome.leftInset === 20 && landscapeHome.contentX === 20 &&
    landscapeHome.rightInset === 44 && landscapeHome.contentWidth === 736,
    'landscape Home keeps its ordinary left inset and clears the right camera');
const ordinaryHome = homeLayout(800, 360, 'mobile', 0);
assert(ordinaryHome.leftInset === 20 && ordinaryHome.contentX === 20 &&
    ordinaryHome.rightInset === 20 && ordinaryHome.contentWidth === 760,
    'an unprofiled landscape Home keeps its original geometry');
assert(handheldOptionsCompact(800, 'mobile', realme) &&
    !handheldOptionsCompact(800, 'mobile', null) && handheldOptionsCompact(360, 'mobile', null),
    'only a profiled phone keeps landscape Quick Options full-page');

const upsideDownArea = {profile: {...realme, transform: 2}, monitor: {width: 360, height: 800}};
const upsideDown = areaSurfaceInsets(upsideDownArea,
    {x: 0, y: 44, width: 360, height: 756}, {width: 360, height: 800}, 0, 8);
near(upsideDown.right, 360 - 827 / 3 + 8, 'upside-down Quick Options clears the camera side');
near(upsideDown.bottom, 44, 'upside-down Quick Options clears the bottom camera');

// A split picker occupies half the panel but its exclusions still use the
// full display. The offset must apply to both the grid and the dock band.
const pickerArea = {...landscapeArea, offset: {x: 400, y: 0}};
const picker = homeLayout(400, 360, 'tablet', 0, {}, {}, null, pickerArea);
near(picker.rightInset, 44, 'right split picker uses full-display camera geometry');
const pickerDock = areaSurfaceInsets(pickerArea,
    {x: 0, y: 360 - picker.bottom, width: 400, height: picker.bottom}, {width: 400, height: 360}, 0, 8);
near(pickerDock.right, 39, 'right split-picker dock clears the bottom corner');
console.log('PASS Realme dual-camera geometry, four rotations, asymmetric Home/dock and Quick Options');

// DisplayConfig supplies the connector, built-in flag and logical transform
// to both Presentation and the no-Presentation greeter fallback.
const displayState = (transform, {connector = 'DSI-1', builtIn = true, x = 0, y = 0} = {}) => [
    null,
    [[[connector], null, {'is-builtin': {deep_unpack: () => builtIn}}]],
    [[x, y, 0, transform, 0, [[connector]]]],
];
for (let transform = 0; transform < 8; transform++) {
    const selected = displayProfileFromState([realme], displayState(transform),
        {x: 0, y: 0, width: 360, height: 800});
    assert(selected?.connector === 'DSI-1' && selected.transform === transform,
        'DisplayConfig selects transform ' + transform);
}
assert(displayProfileFromState([realme], displayState(0, {x: 20}),
    {x: 0, y: 0, width: 360, height: 800}) === null, 'a missing logical monitor has no profile');
assert(displayProfileFromState([realme], displayState(0, {builtIn: false}),
    {x: 0, y: 0, width: 360, height: 800}) === null, 'an external monitor keeps normal insets');
assert(displayProfileFromState([realme], displayState(0, {connector: 'HDMI-1'}),
    {x: 0, y: 0, width: 360, height: 800}) === null, 'an unprofiled connector keeps normal insets');
assert(displayProfileFromState([realme], displayState(8),
    {x: 0, y: 0, width: 360, height: 800})?.transform === 0, 'an invalid transform falls back safely');
assert(sameDisplayMonitor({x: 0, y: 0, width: 360, height: 800},
    {x: 0, y: 0, width: 360, height: 800}), 'the same monitor accepts a reply');
assert(!sameDisplayMonitor({x: 0, y: 0, width: 360, height: 800},
    {x: 0, y: 0, width: 800, height: 360}), 'a stale rotation reply is rejected');
console.log('PASS DisplayConfig profile selection, transforms 0-7, external/missing/stale monitors');

// The standard 34 px panel uses stage-independent logical geometry here. Its
// height is deliberately different from the converged 44 px status bar.
const panelExpected = [[253 / 3 + 8, 39], [39, 44], [39, 39], [39, 39]];
for (let transform = 0; transform < 8; transform++) {
    const rotation = transform % 4;
    const row = rotations[rotation];
    const profile = {...realme, transform};
    const monitor = {width: row.width, height: row.height};
    const safe = statusInsets(profile, monitor, 34, 14, 8);
    if (transform < 4) {
        near(safe.left, panelExpected[transform][0], 'panel transform ' + transform + ' left');
        near(safe.right, panelExpected[transform][1], 'panel transform ' + transform + ' right');
    }
    for (const rect of displayExclusions(profile, monitor)) {
        if (rect.y >= 34) continue;
        if (rect.x < monitor.width / 3)
            assert(safe.left + 0.001 >= rect.x + rect.width + 8,
                'panel transform ' + transform + ' clears a left exclusion');
        if (rect.x + rect.width > monitor.width * 2 / 3)
            assert(safe.right + 0.001 >= monitor.width - rect.x + 8,
                'panel transform ' + transform + ' clears a right exclusion');
    }
}
console.log('PASS standard panel cutout insets in every transform, 34 px height unchanged');

const keyboardExpected = [31, 31, 36, 253 / 3];
for (let transform = 0; transform < 8; transform++) {
    const rotation = transform % 4;
    const row = rotations[rotation];
    const profile = {...realme, transform};
    const monitor = {width: row.width, height: row.height};
    const clearance = bottomCornerClearance(profile, monitor);
    if (transform < 4)
        near(clearance, keyboardExpected[transform], 'keyboard transform ' + transform + ' clearance');
    for (const rect of displayExclusions(profile, monitor)) {
        if (rect.y + rect.height < monitor.height - 0.5 ||
            (rect.x > 0.5 && rect.x + rect.width < monitor.width - 0.5)) continue;
        assert(clearance + 0.001 >= rect.height,
            'keyboard transform ' + transform + ' clears a bottom corner');
    }
}
console.log('PASS greeter keyboard bottom-corner clearance in every transform');

function assertContentClear(content, surface, profile, monitor, label) {
    assert(content.x >= surface.x - 0.001 && content.y >= surface.y - 0.001 &&
        content.x + content.width <= surface.x + surface.width + 0.001 &&
        content.y + content.height <= surface.y + surface.height + 0.001,
    label + ' stays inside its unchanged surface');
    for (const rect of displayExclusions(profile, monitor)) {
        const intersects = surface.x < rect.x + rect.width && surface.x + surface.width > rect.x &&
            surface.y < rect.y + rect.height && surface.y + surface.height > rect.y;
        if (!intersects) continue;
        const clear = content.x >= rect.x + rect.width + 8 - 0.001 ||
            content.x + content.width <= rect.x - 8 + 0.001 ||
            content.y >= rect.y + rect.height + 8 - 0.001 ||
            content.y + content.height <= rect.y - 8 + 0.001;
        assert(clear, label + ' clears exclusion ' + JSON.stringify(rect) + ' with its gap');
    }
}

function loginContent(profile, monitor, surface) {
    const original = {...surface};
    const insets = surfaceInsets(profile, monitor, surface, 0, 8);
    const content = insetBox(surface, insets);
    assert(JSON.stringify(surface) === JSON.stringify(original),
        'login surface allocation is not mutated');
    assertContentClear(content, surface, profile, monitor, 'login content');
    return {insets, content};
}

// Compact portrait auth: the transparent card keeps its original box while
// its wrapper and auth width move above and beside the bottom exclusions.
for (const transform of [0, 2]) {
    const profile = {...realme, transform};
    const monitor = {width: 360, height: 800};
    const surface = {x: 16, y: 320, width: 328, height: 464};
    const {insets, content} = loginContent(profile, monitor, surface);
    near(insets.left, 23, 'compact transform ' + transform + ' left content');
    near(insets.right, transform === 0 ? 23 : 344 - 827 / 3 + 8,
        'compact transform ' + transform + ' right content');
    near(insets.bottom, transform === 0 ? 23 : 28,
        'compact transform ' + transform + ' bottom content');
    assert(content.width - 16 > 0, 'compact transform ' + transform + ' retains auth width');
}
// A keyboard-reduced content height still uses the full display for profile
// selection; exclusions below the reduced card do not add stale bottom padding.
const reducedCompact = loginContent({...realme, transform: 0}, {width: 360, height: 800},
    {x: 16, y: 160, width: 328, height: 224});
near(reducedCompact.insets.bottom, 0, 'reduced compact login has no bottom-corner padding');

// Poster landscape auth, in both text directions. The card surface remains
// 480x320 at its original location; only its content wrapper is inset.
for (const transform of [1, 3]) for (const rtl of [false, true]) {
    const profile = {...realme, transform};
    const monitor = {width: 800, height: 360};
    const surface = {x: rtl ? 20 : 300, y: 20, width: 480, height: 320};
    const {insets} = loginContent(profile, monitor, surface);
    const expected = transform === 1
        ? (rtl ? {left: 19, right: 0, bottom: 19} : {left: 0, right: 24, bottom: 19})
        : (rtl ? {left: 24, right: 0, bottom: 348 - 827 / 3} : {left: 0, right: 19, bottom: 19});
    near(insets.left, expected.left, 'poster transform ' + transform + ' rtl ' + rtl + ' left content');
    near(insets.right, expected.right, 'poster transform ' + transform + ' rtl ' + rtl + ' right content');
    near(insets.bottom, expected.bottom, 'poster transform ' + transform + ' rtl ' + rtl + ' bottom content');
}
const reducedPoster = loginContent({...realme, transform: 1}, {width: 800, height: 360},
    {x: 300, y: 20, width: 480, height: 140});
near(reducedPoster.insets.right, 24, 'reduced poster login still clears the rotated pill');
near(reducedPoster.insets.bottom, 0, 'reduced poster login ignores exclusions below its content');

// Clock allocations use the same surface-preserving content calculation in
// compact and poster modes, in both directions and all eight transforms.
for (let transform = 0; transform < 8; transform++) {
    const rotation = transform % 4;
    const row = rotations[rotation];
    const profile = {...realme, transform};
    const monitor = {width: row.width, height: row.height};
    if (row.width <= 700) {
        const clockHeight = Math.min(row.height * 0.35, 160);
        const center = row.height * 0.23;
        const surface = {x: 16, y: Math.max(8, center - clockHeight / 2),
            width: row.width - 32, height: clockHeight};
        loginContent(profile, monitor, surface);
    } else for (const rtl of [false, true]) {
        const cardWidth = 480;
        const availableWidth = Math.max(0, row.width - cardWidth - 96);
        const clockHeight = Math.min(row.height - 112, 250);
        const surface = {x: rtl ? row.width - 64 - availableWidth : 64,
            y: row.height - 56 - clockHeight, width: availableWidth, height: clockHeight};
        loginContent(profile, monitor, surface);
    }
}
console.log('PASS compact/poster login and clock content clearance with unchanged surfaces');

