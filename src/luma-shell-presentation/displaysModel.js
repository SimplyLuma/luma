// SPDX-License-Identifier: Apache-2.0
// Pure rules for a tablet with other displays attached (displays.js).

// The tablet is its built-in panel; without one, the primary display.
export function tabletIndex(displays, primary) {
    return displays.find(({builtIn}) => builtIn)?.index ?? primary;
}

// The same display again: the same one on the same connector, else the same
// one on another connector when only one matches.
export function matchDisplay(displays, wanted, tablet) {
    const external = displays.filter(({index}) => index !== tablet);
    const same = external.filter(({id}) => id === wanted.id);
    return same.find(({connector}) => connector === wanted.connector) ?? (same.length === 1 ? same[0] : null);
}

export function relativePlace(rect, monitor) {
    return {x: rect.x - monitor.x, y: rect.y - monitor.y, width: rect.width, height: rect.height};
}

export function samePlace(a, b) {
    return a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;
}

// A remembered place on a display that may have another size or position now.
export function fitPlace(rect, monitor) {
    const width = Math.min(rect.width, monitor.width), height = Math.min(rect.height, monitor.height);
    return {x: monitor.x + Math.max(0, Math.min(rect.x, monitor.width - width)),
        y: monitor.y + Math.max(0, Math.min(rect.y, monitor.height - height)), width, height};
}

// The size an app takes as a window: the one it had before the tablet made it
// full screen, else a share of the display.
export function windowedSize(saved, tablet, area) {
    if (saved && saved.width > 0 && saved.height > 0 &&
        (saved.width < tablet.width || saved.height < tablet.height) &&
        saved.width <= area.width && saved.height <= area.height)
        return {width: saved.width, height: saved.height};
    return {width: Math.round(area.width * .7), height: Math.round(area.height * .8)};
}

// Windows back on their display, with how far up each was when it went away:
// the ones to raise, from the back, so that they overlap as they did. None
// when they already do.
export function restack(depths, stacked) {
    const now = stacked.filter(window => depths.has(window));
    const wanted = [...now].sort((a, b) => depths.get(a) - depths.get(b));
    return now.every((window, index) => window === wanted[index]) ? [] : wanted;
}
