// SPDX-License-Identifier: Apache-2.0
// The rules of the emergency keypad that need no Shell: where its button may
// show, what fits on the screen, and what each key does. Pure (no GI
// imports), tested by tests/gnome-shell/emergency-call-policy.js.

// Computers never show the button, whatever modem card is in them: they are
// not what anyone reaches for to call for help, and their lock screen stays
// as it is. A phone's firmware often names no chassis at all.
const COMPUTERS = new Set(['desktop', 'laptop', 'convertible', 'server', 'vm', 'container']);

export function mayCall({chassis = '', voiceModem = false, imsService = false, seenBefore = false} = {}) {
    if (COMPUTERS.has(chassis))
        return false;
    return voiceModem || imsService || seenBefore;
}

export const MAX_DIGITS = 15;
export const LIVE = new Set(['calling', 'active', 'ending']);

export function typed(number, key) {
    if (key === 'delete')
        return number.slice(0, -1);
    return /^[0-9]$/.test(key) && number.length < MAX_DIGITS ? number + key : number;
}

export function clock(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

// Logical pixels. Portrait, and square screens: number, keys, call key from
// top to bottom. Low screens: number and call key beside the keys. A key is
// never lower than 48.
export function padLayout(width, height, textScale = 1) {
    const beside = height < 480 && width > height;
    const text = Math.round(150 * Math.max(1, textScale));
    const rest = beside ? 32 : 24 + text + 84 + 32;
    const row = Math.max(48, Math.min(80, Math.floor((height - rest) / 4)));
    const column = beside ? Math.min(360, Math.floor((width - 72) / 2)) : Math.min(360, width - 48);
    return {beside, row, column, key: Math.floor(column / 3), top: height >= 700 ? 72 : 16};
}
