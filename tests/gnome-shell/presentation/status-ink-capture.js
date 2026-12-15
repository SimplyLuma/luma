// SPDX-License-Identifier: Apache-2.0
// Every status-ink decision comes from one bounded native stage capture. In Mobile, an ordinary app
// filling the screen below the bar lends the bar its top colour: the capture reads the app's top row.
// Run: gjs -m status-ink-capture.js (node status-ink-capture.js works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const files = gjs ? (await import('gi://GLib')).default : await import('node:fs');
const read = path => {
    if (!gjs) return files.readFileSync(new URL(`../../../src/luma-shell-presentation/${path}`, import.meta.url), 'utf8');
    const here = files.path_get_dirname(files.filename_from_uri(import.meta.url)[0]);
    const file = files.build_filenamev([here, '..', '..', '..', 'src', 'luma-shell-presentation', path]);
    return new TextDecoder().decode(files.file_get_contents(file)[1]);
};
const fail = message => { throw new Error(message); };
const assert = {
    ok: (value, message) => value || fail(message ?? 'expected a true value'),
    equal: (actual, expected, message) => actual === expected ||
        fail(`${message ?? 'equal'}: ${JSON.stringify(actual)} !== ${JSON.stringify(expected)}`),
    deepEqual: (actual, expected, message) => JSON.stringify(actual) === JSON.stringify(expected) ||
        fail(`${message ?? 'deepEqual'}: ${JSON.stringify(actual)} !== ${JSON.stringify(expected)}`),
};
const source=read('presentation.js');
const start=source.indexOf('    _tintsStatus(window) {'), end=source.indexOf('\n    }\n',source.indexOf('    _sampleInk() {'))+7;
assert.ok(start>0&&end>start,'presentation.js keeps _tintsStatus(), _tintFrom() and _sampleInk() together');
let captures=0, points, pixels;
const GLib={Variant:class {constructor(type,value){assert.equal(type,'a(ii)');this.value=value;}}};
const Shell={Screenshot:class {pick_colors(value){captures++;points=value.value;return {deep_unpack:()=>pixels};}}};
const Main={layoutManager:{primaryMonitor:{x:10,y:20,width:1000,height:2000},
    getWorkAreaForMonitor:()=>({x:10,y:64,width:1000,height:1956})}};
const inkFor=colors=>colors.map(color=>color.red).join(',');
const clientFullscreen=window=>Boolean(window.clientFullscreen);
const context={};
new Function('GLib','Shell','Main','inkFor','clientFullscreen',
    `this.Presentation=class{${source.slice(start,end)}}`).call(context,GLib,Shell,Main,inkFor,clientFullscreen);
const presentation=placed=>Object.assign(new context.Presentation(),{_home:{visible:false},mode:'mobile',_scale:2,
    _destroyed:false,updates:0,_status:{visible:true,y:20,height:44},_placesInWorkArea:()=>placed,
    _updateStatusStyle(){this.updates++;}});
const window={minimized:false,get_monitor:()=>0,get_frame_rect:()=>({x:10,y:64,width:1000,height:1956})};

// Android task windows (and anything not placed below the bar) keep ink from the row under the bar.
pixels=[[1,10,20,255],[2,10,20,255],[3,10,20,255],[4,10,20,255],[5,10,20,255],[6,10,20,255]];
const android=Object.assign(presentation(false),{_statusWindow:window});
android._sampleInk();
assert.equal(captures,1,'one status sample makes one native capture');
assert.equal(JSON.stringify(points),JSON.stringify([[70,22],[310,22],[710,22],[950,22],[70,2017],[950,2017]]),
    'the batch contains the four status and two gesture-edge points');
assert.deepEqual({...android._sampledInk},{all:'1,2,3,4',left:'1,2',right:'3,4',bottom:'5,6'});
assert.equal(android._statusTint,null);
assert.equal(android.updates,1);
assert.equal(android._inkSampling,false);

// An app filling the screen below the bar: its top row (bar foot + edge), the colour most samples share.
pixels=[[40,41,44,255],[40,41,44,255],[200,10,10,255],[41,42,45,255],[5,10,20,255],[6,10,20,255]];
const app=Object.assign(presentation(true),{_statusWindow:window});
app._sampleInk();
assert.equal(captures,2);
assert.equal(JSON.stringify(points.slice(0,4)),JSON.stringify([[70,66],[310,66],[710,66],[950,66]]),
    'tinting samples the app row just under the bar');
assert.deepEqual({...app._statusTint},{red:40,green:41,blue:44},'the bar takes the shared top colour, not the outlier');
assert.deepEqual({...app._sampledInk},{all:'40',left:'40',right:'40',bottom:'5,6'},'ink follows the tint');

// A client fullscreen, a minimized window, Home or the app switcher: no tint. Tablet never tints: its
// windows draw their own background under the bar, side by side too.
for (const [label, setup] of [['client fullscreen',p=>{p._statusWindow={...window,clientFullscreen:true};}],
    ['minimized',p=>{p._statusWindow={...window,minimized:true};}],
    ['home',p=>{p._statusWindow=window;p._home={visible:true};}],
    ['the app switcher',p=>{p._statusWindow=window;p._tasks={_switcherPopup:{}};}],
    ['Tablet',p=>{p._statusWindow=window;p.mode='tablet';}]]) {
    const p=presentation(true); setup(p);
    assert.equal(p._tintsStatus(p._statusWindow),false,`${label} keeps the bar untinted`);
}
(globalThis.print ?? console.log)('status ink capture and app tint: ok');
