// SPDX-License-Identifier: Apache-2.0
// Display exclusions are device metadata in native pixels, never a mode heuristic.
function validDisplay(value) {
    if (!value || typeof value !== 'object' || !Number.isFinite(value.nativeWidth) ||
        !Number.isFinite(value.nativeHeight) || value.nativeWidth <= 0 || value.nativeHeight <= 0 ||
        !Array.isArray(value.cutouts) || value.cutouts.length > 16 ||
        (value.connector !== undefined && (typeof value.connector !== 'string' || !value.connector)))
        return false;
    return value.cutouts.every(r => ['x', 'y', 'width', 'height'].every(k => Number.isFinite(r[k])) &&
        r.x >= 0 && r.y >= 0 && r.width > 0 && r.height > 0 &&
        r.x + r.width <= value.nativeWidth && r.y + r.height <= value.nativeHeight);
}

// Schema 1: one display profile (its connector is optional).
export function readDisplayGeometry(text) {
    try {
        const value = JSON.parse(text);
        return value.schema === 1 && validDisplay(value) ? value : null;
    } catch { return null; }
}

// Every display profile in a file. Schema 2 lists several displays (a
// foldable's inner and outer panels), each naming its connector; schema 1
// files are read as a one-entry list.
export function readDisplayProfiles(text) {
    try {
        const value = JSON.parse(text);
        if (value.schema === 1)
            return validDisplay(value) ? [value] : null;
        if (value.schema !== 2 || !Array.isArray(value.displays) ||
            value.displays.length === 0 || value.displays.length > 8)
            return null;
        const connectors = value.displays.map(display => display?.connector);
        if (!value.displays.every(display => validDisplay(display) && typeof display.connector === 'string') ||
            new Set(connectors).size !== connectors.length)
            return null;
        return value.displays;
    } catch { return null; }
}

// The profile for the current primary display, or null. Nothing is
// discarded: the next monitor change selects again from all profiles.
export function selectDisplayProfile(profiles, connector, builtIn, transform = 0) {
    if (!profiles || !builtIn)
        return null;
    const profile = profiles.find(entry => entry.connector && entry.connector === connector) ??
        profiles.find(entry => !entry.connector);
    return profile ? {...profile, transform} : null;
}

// Select the profile for a logical monitor from Mutter DisplayConfig's
// GetCurrentState reply. The public Meta.Monitor API does not expose the
// logical transform, so both the session and the greeter fallback use this
// same selector rather than guessing rotation from width and height.
export function displayProfileFromState(profiles, state, monitor) {
    if (!profiles || !monitor || !Array.isArray(state))
        return null;
    const logical = state[2]?.find(entry => entry[0] === monitor.x && entry[1] === monitor.y);
    if (!logical)
        return null;
    const connector = logical[5]?.[0]?.[0];
    const transform = Number.isInteger(logical[3]) && logical[3] >= 0 && logical[3] <= 7
        ? logical[3] : 0;
    const native = state[1]?.find(entry => entry[0]?.[0] === connector);
    const builtInValue = native?.[2]?.['is-builtin'];
    const builtIn = builtInValue?.deep_unpack ? builtInValue.deep_unpack() : builtInValue;
    return selectDisplayProfile(profiles, connector, builtIn === true, transform);
}

export function sameDisplayMonitor(a, b) {
    return !!a && !!b && a.x === b.x && a.y === b.y &&
        a.width === b.width && a.height === b.height;
}

export function displayExclusions(profile, monitor) {
    if (!profile || (profile.connector && monitor.connector && profile.connector !== monitor.connector)) return [];
    const transform = profile.transform ?? 0;
    const rotation = transform % 4;
    const nw = profile.nativeWidth, nh = profile.nativeHeight;
    return profile.cutouts.map(rect => {
        let {x, y, width: w, height: h} = rect;
        if (transform >= 4) x = nw - x - w;
        let rw = nw, rh = nh;
        if (rotation === 1) { [x, y, w, h] = [nh - y - h, x, h, w]; [rw, rh] = [nh, nw]; }
        else if (rotation === 2) [x, y] = [nw - x - w, nh - y - h];
        else if (rotation === 3) { [x, y, w, h] = [y, nw - x - w, h, w]; [rw, rh] = [nh, nw]; }
        return {x: x * monitor.width / rw, y: y * monitor.height / rh,
            width: w * monitor.width / rw, height: h * monitor.height / rh};
    });
}

// Logical clearance from each physical display edge. Unlike surfaceInsets,
// this describes the exclusion itself, not the content anchored inside a box:
// Android's existing top/bottom inset ABI consumes the vertical values.
export function edgeInsets(profile, monitor, gap = 8) {
    const insets = {left: 0, right: 0, top: 0, bottom: 0};
    for (const r of displayExclusions(profile, monitor)) {
        if (r.x <= 0.5) insets.left = Math.max(insets.left, r.x + r.width + gap);
        if (r.x + r.width >= monitor.width - 0.5)
            insets.right = Math.max(insets.right, monitor.width - r.x + gap);
        if (r.y <= 0.5) insets.top = Math.max(insets.top, r.y + r.height + gap);
        if (r.y + r.height >= monitor.height - 0.5)
            insets.bottom = Math.max(insets.bottom, monitor.height - r.y + gap);
    }
    return insets;
}

// Logical pixels the panel outline takes from the bottom edge at its sides:
// the tallest exclusion that touches the bottom edge and a side edge (a
// rounded corner). Content running edge to edge, such as the on-screen
// keyboard's outer keys, stays above it.
export function bottomCornerClearance(profile, monitor) {
    let clearance = 0;
    for (const r of displayExclusions(profile, monitor)) {
        if (r.y + r.height < monitor.height - 0.5)
            continue;
        if (r.x <= 0.5 || r.x + r.width >= monitor.width - 0.5)
            clearance = Math.max(clearance, r.height);
    }
    return clearance;
}

export function statusInsets(profile, monitor, height, edge = 12, gap = 8) {
    let left = edge, right = edge;
    for (const r of displayExclusions(profile, monitor)) {
        if (r.y >= height) continue;
        if (r.x < monitor.width / 3) left = Math.max(left, r.x + r.width + gap);
        if (r.x + r.width > monitor.width * 2 / 3) right = Math.max(right, monitor.width - r.x + gap);
    }
    return {left, right};
}

export function avoidDisplayExclusions(profile, monitor, box, gap = 8) {
    const obstacles = displayExclusions(profile, monitor).filter(r => r.y < box.y + box.height && r.y + r.height > box.y);
    let spans = [[0, monitor.width]];
    for (const r of obstacles) {
        spans = spans.flatMap(([start, end]) => r.x - gap >= end || r.x + r.width + gap <= start ? [[start, end]] :
            [[start, Math.max(start, r.x - gap)], [Math.min(end, r.x + r.width + gap), end]]);
    }
    const fits = spans.filter(([start, end]) => end - start >= box.width)
        .map(([start, end]) => Math.max(start, Math.min(box.x, end - box.width)))
        .sort((a, b) => Math.abs(a - box.x) - Math.abs(b - box.x));
    return fits.length ? {...box, x: fits[0]} : {...box,
        y: Math.max(box.y, ...obstacles.map(r => r.y + r.height + gap))};
}

// Insets for content inside a surface whose edge/center anchor stays fixed.
export function surfaceInsets(profile, monitor, box, edge = 16, gap = 8) {
    const insets = {left: edge, right: edge, top: edge, bottom: 0};
    for (const r of displayExclusions(profile, monitor)) {
        if (r.x >= box.x + box.width || r.x + r.width <= box.x ||
            r.y >= box.y + box.height || r.y + r.height <= box.y) continue;
        const left = r.x < monitor.width / 3;
        const right = !left && r.x + r.width > monitor.width * 2 / 3;
        if (left)
            insets.left = Math.max(insets.left, r.x + r.width + gap - box.x);
        else if (right)
            insets.right = Math.max(insets.right, box.x + box.width - r.x + gap);
        // A bottom-edge exclusion shortens the usable surface even when it is
        // also in a side third (the opposite landscape camera is one case).
        if (r.y + r.height >= box.y + box.height - 0.5 &&
            r.y >= box.y + box.height / 2)
            insets.bottom = Math.max(insets.bottom, box.y + box.height - r.y + gap);
        else if (!left && !right)
            insets.top = Math.max(insets.top, r.y + r.height + gap - box.y);
    }
    return insets;
}

// Insets for a surface nested inside the profiled display (a split-picker
// Home pane, for example). Box coordinates stay local to that surface; the
// offset places it in the full-display coordinate system used by the profile.
export function areaSurfaceInsets(safeArea, box, fallbackMonitor, edge = 16, gap = 8) {
    const offset = safeArea?.offset ?? {x: 0, y: 0};
    return surfaceInsets(safeArea?.profile ?? null, safeArea?.monitor ?? fallbackMonitor,
        {...box, x: box.x + (offset.x ?? 0), y: box.y + (offset.y ?? 0)}, edge, gap);
}

// Clamp a content box inside its surface after applying logical insets. The
// surface itself keeps its allocation; only its content moves clear of an
// exclusion. Degenerate boxes collapse to an edge instead of becoming
// negative-width allocations.
export function insetBox(box, insets) {
    const x1 = Math.max(box.x, Math.min(box.x + box.width, box.x + (insets.left ?? 0)));
    const y1 = Math.max(box.y, Math.min(box.y + box.height, box.y + (insets.top ?? 0)));
    const x2 = Math.max(x1, Math.min(box.x + box.width,
        box.x + box.width - (insets.right ?? 0)));
    const y2 = Math.max(y1, Math.min(box.y + box.height,
        box.y + box.height - (insets.bottom ?? 0)));
    return {x: x1, y: y1, width: x2 - x1, height: y2 - y1};
}
