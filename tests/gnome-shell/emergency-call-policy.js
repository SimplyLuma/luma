// SPDX-License-Identifier: Apache-2.0
// Where the emergency button shows, what a key does and what fits
// (src/luma-shell-presentation/emergencyCallModel.js).
// Run: gjs -m emergency-call-policy.js js/ui/lumaPresentation/emergencyCallModel.js
// (node emergency-call-policy.js ... works too).
const gjs = typeof globalThis.ARGV !== 'undefined';
const model = (gjs ? globalThis.ARGV : process.argv.slice(2))[0];
const url = gjs ? (await import('gi://Gio')).default.File.new_for_commandline_arg(model).get_uri()
    : (await import('node:url')).pathToFileURL(model).href;
const {MAX_DIGITS, clock, mayCall, padLayout, typed} = await import(url);
const check = (name, ok) => {
    if (!ok)
        throw new Error(name);
};

check('a phone with a modem', mayCall({chassis: 'handset', voiceModem: true}));
check('a phone whose firmware names no chassis', mayCall({voiceModem: true}));
check('a call service without a modem on the bus', mayCall({imsService: true}));
check('a phone whose modem is away', mayCall({chassis: 'handset', seenBefore: true}));
check('no modem, no button', !mayCall({chassis: 'handset'}) && !mayCall());
for (const chassis of ['laptop', 'desktop', 'convertible', 'server', 'vm'])
    check(`never on a ${chassis}`, !mayCall({chassis, voiceModem: true, imsService: true, seenBefore: true}));

check('digits', typed(typed('11', '2'), '7') === '1127');
check('delete', typed('112', 'delete') === '11' && typed('', 'delete') === '');
check('nothing else is typed', ['*', '#', '+', 'a', '12', ''].every(key => typed('1', key) === '1'));
check('a pocket types no endless number', typed('1'.repeat(MAX_DIGITS), '1').length === MAX_DIGITS);
check('the clock', clock(0) === '0:00' && clock(65.9) === '1:05' && clock(-1) === '0:00');

for (const [name, width, height] of [['Fairphone', 402, 874], ['small phone', 360, 640], ['Titan', 540, 540],
    ['open Fold', 820, 850], ['tablet', 1280, 800], ['on its side', 874, 402], ['small, on its side', 640, 360]]) {
    for (const text of [1, 1.25, 1.5]) {
        const {beside, row, column, key, top} = padLayout(width, height, text);
        check(`${name}, text ${text}: keys can be hit`, row >= 48 && key >= 48);
        check(`${name}, text ${text}: it fits in width`, (beside ? 2 : 1) * column + 48 <= width);
        const used = 4 * row + (beside ? 32 : top + 76 + 24);
        check(`${name}, text ${text}: it fits in height`, used + (beside ? 0 : 100) <= height);
    }
}
console.log('emergency call policy: PASS');
