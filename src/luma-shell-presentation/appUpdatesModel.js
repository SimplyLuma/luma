// SPDX-License-Identifier: GPL-2.0-or-later
// What a row of org.projectluma.ApplicationUpdates1 means, and the sizes of
// its mark. No Shell types: tests/gnome-shell/app-updates.js runs it alone.
// The mark and the ring are Filer's (nautilus-update-mark.c): the disc takes a
// share of the icon and lies in its lower end corner, the ring runs along the
// icon's edge. Neither needs room of its own.
const DISC_SHARE = 20 / 64;
const DISC_MIN = 11;
const DISC_MAX = 24;

export const NOTHING = Object.freeze({state: '', progress: 0, message: '', removable: false});

// One application's row, from the service's a{sv}. Unknown states are not shown.
export function parseRow(row) {
    const state = ['available', 'held', 'queued', 'updating', 'failed'].includes(row?.state) ? row.state : '';
    const progress = Number(row?.progress);
    return {
        state,
        progress: Number.isFinite(progress) ? Math.min(1, Math.max(0, progress)) : 0,
        message: typeof row?.message === 'string' ? row.message : '',
        removable: row?.removable === true,
    };
}

export const isWaiting = row => ['available', 'held', 'failed'].includes(row.state);
export const isRunning = row => ['queued', 'updating'].includes(row.state);

// What the view shows for a row: the mark, the ring, or neither.
export function look(row) {
    return isRunning(row) ? 'ring' : isWaiting(row) ? 'mark' : '';
}

// Filer's sizes for an icon of `side` logical pixels.
export function markSize(side) {
    return Math.min(DISC_MAX, Math.max(DISC_MIN, Math.round(side * DISC_SHARE)));
}

export function ringWidth(side) {
    return Math.max(2, side / 24);
}
