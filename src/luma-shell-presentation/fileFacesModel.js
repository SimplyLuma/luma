// SPDX-License-Identifier: GPL-2.0-or-later
// Pixels, names and places of files, without a Shell, so they can be tested.

// Rounds the corners of RGBA pixels, in place.
export function roundCorners(pixels, width, height, stride, radius) {
    const r = Math.min(Math.ceil(radius), width >> 1, height >> 1);
    for (let y = 0; y < r; y++) {
        for (let x = 0; x < r; x++) {
            const cover = r - Math.hypot(r - x - .5, r - y - .5) + .5;
            if (cover >= 1)
                continue;
            const keep = Math.max(0, cover);
            for (const at of [y * stride + x * 4, y * stride + (width - 1 - x) * 4,
                (height - 1 - y) * stride + x * 4, (height - 1 - y) * stride + (width - 1 - x) * 4])
                pixels[at + 3] = Math.round(pixels[at + 3] * keep);
        }
    }
}

// Lays a picture with holes on a checker, in place.
export function layOnChecker(pixels, width, height, stride, cell, [a, b]) {
    for (let y = 0; y < height; y++) {
        const row = Math.floor(y / cell) & 1;
        for (let x = 0; x < width; x++) {
            const at = y * stride + x * 4, alpha = pixels[at + 3];
            if (alpha === 255)
                continue;
            const under = ((Math.floor(x / cell) & 1) === row ? a : b) * (255 - alpha);
            for (let i = at; i < at + 3; i++)
                pixels[i] = Math.round((pixels[i] * alpha + under) / 255);
            pixels[at + 3] = 255;
        }
    }
}

// One line or two, for a name in `width`: the sum of its letters' widths. Letters
// that join, and a sum too close to call, are measured as they stand. `widths`
// is a Float32Array for the letters up to its length, zero while unknown.
const joins = code => code >= 0x300 && code < 0x370 || code >= 0x530 && code < 0x1e00 ||
    code >= 0x2028 && code < 0x3000 || code >= 0xa000 && code < 0xac00 || code >= 0xd800;
export function linesOf(name, width, widths, measure) {
    let sum = 0;
    const length = name.length;
    for (let i = 0; i < length; i++) {
        const code = name.charCodeAt(i);
        if (joins(code))
            return measure(name) > width ? 2 : 1;
        if (widths[code] === 0)
            widths[code] = measure(name[i]);
        sum += widths[code];
        if (sum > width + 4)
            return 2;
    }
    return sum < width - 4 ? 1 : measure(name) > width ? 2 : 1;
}

// Where the files stand. `lines` has one entry for each file: 1 or 2.
// A row is as tall as its tallest name; all numbers are stage pixels.
export class GridPlaces {
    constructor({width, count, lines, tile, gap, rowGap, height, scale}) {
        this.count = count;
        this.columns = Math.max(1, Math.floor((width + gap) / (tile + gap)));
        this._pitch = (width + gap) / this.columns;
        this._gap = gap;
        const rows = Math.ceil(count / this.columns);
        this.tops = new Float64Array(rows + 1);
        for (let row = 0; row < rows; row++) {
            let two = 1;
            const end = Math.min(count, (row + 1) * this.columns);
            for (let i = row * this.columns; i < end && two < 2; i++)
                two = lines[i] ?? 1;
            this.tops[row + 1] = this.tops[row] + (height(two) * scale + rowGap);
        }
        this.rows = rows;
        this.rowGap = rowGap;
        this.extent = Math.max(0, this.tops[rows] - rowGap);
    }

    row(at) {
        let low = 0, high = this.rows;
        while (low < high) {
            const middle = (low + high) >> 1;
            if (this.tops[middle + 1] > at)
                high = middle;
            else
                low = middle + 1;
        }
        return low;
    }

    box(index) {
        const row = Math.floor(index / this.columns), column = index % this.columns;
        const x = Math.round(column * this._pitch), end = Math.round((column + 1) * this._pitch - this._gap);
        return {x, y: this.tops[row], width: end - x, height: this.tops[row + 1] - this.tops[row] - this.rowGap};
    }

    // The files between two heights, and a row more each way.
    range(from, to) {
        return [Math.max(0, this.row(from) - 1) * this.columns,
            Math.min(this.count, (this.row(to) + 2) * this.columns)];
    }

    step(index, key, page) {
        const last = this.count - 1;
        const by = {left: -1, right: 1, up: -this.columns, down: this.columns}[key];
        if (by !== undefined) {
            const next = index + by;
            if (next >= 0 && next <= last)
                return next;
            // Down from the row before a short last one goes to its end.
            return key === 'down' && Math.floor(index / this.columns) < this.rows - 1 ? last : index;
        }
        const row = this.row(this.box(index).y + (key === 'pagedown' ? page : -page));
        const next = Math.max(0, Math.min(this.rows - 1, row)) * this.columns + index % this.columns;
        return Math.max(0, Math.min(last, next));
    }
}

export class RowPlaces {
    constructor({count, tile, height}) {
        this.count = count;
        this.columns = Math.max(1, count);
        this._tile = tile;
        this._height = height;
        this.extent = count * tile;
    }

    box(index) {
        return {x: index * this._tile, y: 0, width: this._tile, height: this._height};
    }

    range(from, to) {
        return [Math.max(0, Math.floor(from / this._tile) - 2),
            Math.min(this.count, Math.ceil(to / this._tile) + 2)];
    }

    step(index, key, page) {
        const pages = Math.max(1, Math.floor(page / this._tile) - 1);
        const by = {left: -1, up: -1, right: 1, down: 1, pageup: -pages, pagedown: pages}[key];
        return Math.max(0, Math.min(this.count - 1, index + by));
    }
}

// Which file a place has after a change in the list: files before it stay,
// files after it move, and one that was taken out has none (-1).
export function movedIndex(index, at, removed, added) {
    if (index < at)
        return index;
    return index < at + removed ? -1 : index + added - removed;
}
