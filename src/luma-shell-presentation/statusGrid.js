// SPDX-License-Identifier: Apache-2.0
// Geometry of the status island, shared by its native layout and its tests.
//
// The grid is made of equal modules. An item takes one, or as many whole ones
// as its widest value needs (a battery with its percentage takes two), so
// everything stays on the same columns and no value moves its neighbours.
export const STATUS_CAPACITY = 8;

// Two rows as even as the order allows, the longer one first.
function twoRows(spans) {
    let best = null;
    for (let split = 1; split < spans.length; split++) {
        const first = spans.slice(0, split).reduce((a, b) => a + b, 0);
        const second = spans.slice(split).reduce((a, b) => a + b, 0);
        const columns = Math.max(first, second);
        if (!best || columns < best.columns || (columns === best.columns && first >= second && best.first < best.second))
            best = {columns, first, second, split};
    }
    return best ? [spans.slice(0, best.split), spans.slice(best.split)] : [spans];
}

function filledRows(spans, columns) {
    const rows = [[]];
    let used = 0;
    for (const span of spans) {
        if (used + span > columns && rows.at(-1).length) {
            rows.push([]);
            used = 0;
        }
        rows.at(-1).push(span);
        used += span;
    }
    return rows;
}

// items: how many one-module items there are, or a list of {span, keep}.
// Past eight modules the last items that may be left out make room for one
// "more" cell, which takes their place; an item with keep always stays.
// Each cell names the item it is for (-1 for more).
export function statusGrid(items, maxColumns = 4) {
    const list = (typeof items === 'number' || !Array.isArray(items)
        ? Array(Math.max(0, Math.floor(Number(items) || 0))).fill({}) : items)
        .map((item, index) => ({
            index,
            span: Math.max(1, Math.min(maxColumns, Math.ceil(Number(item.span) || 1))),
            keep: Boolean(item.keep),
        }));
    const total = cells => cells.reduce((sum, cell) => sum + cell.span, 0);
    const shown = [...list];
    const hidden = [];
    while (total(shown) + (hidden.length ? 1 : 0) > STATUS_CAPACITY) {
        const last = shown.findLastIndex(item => !item.keep);
        if (last < 0)
            break;
        hidden.unshift(...shown.splice(last, 1));
    }
    if (hidden.length) {
        const place = shown.findIndex(item => item.index > hidden[0].index);
        shown.splice(place < 0 ? shown.length : place, 0, {index: -1, span: 1});
    }
    const spans = shown.map(item => item.span);
    const rows = maxColumns < 4 ? filledRows(spans, maxColumns)
        : total(shown) <= 3 ? [spans] : twoRows(spans);
    const columns = Math.max(1, ...rows.map(row => row.reduce((a, b) => a + b, 0)));
    const cells = [];
    rows.forEach((row, rowIndex) => {
        // Every row starts at the first column: no half cells, so what stands
        // above what never depends on how many there are.
        let column = 0;
        for (const span of row) {
            const {index} = shown[cells.length];
            cells.push({row: rowIndex, column, span, index, more: index < 0});
            column += span;
        }
    });
    return {columns, rows: Math.max(1, rows.length), cells, overflow: hidden.length,
        hidden: hidden.map(item => item.index)};
}
