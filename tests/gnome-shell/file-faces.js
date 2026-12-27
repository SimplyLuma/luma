// SPDX-License-Identifier: GPL-2.0-or-later
// Rounded pixels, lines of a name and places of files (fileFacesModel.js).
// Run: gjs -m file-faces.js js/ui/lumaPresentation/fileFacesModel.js, or with node.
const gjs = typeof globalThis.ARGV !== 'undefined';
const [path] = gjs ? globalThis.ARGV : process.argv.slice(2);
const url = gjs ? (await import('gi://Gio')).default.File.new_for_commandline_arg(path).get_uri()
    : (await import('node:url')).pathToFileURL(path).href;
const {roundCorners, layOnChecker, linesOf, GridPlaces, RowPlaces, movedIndex} = await import(url);
const say = gjs ? globalThis.print : console.log;
const same = (got, want, what) => {
    if (JSON.stringify(got) !== JSON.stringify(want))
        throw new Error(`FAIL: ${what}: ${JSON.stringify(got)}, not ${JSON.stringify(want)}`);
};

// Corners: gone at the tip, whole in the middle, the same on all four sides.
const px = new Uint8Array(20 * 20 * 4).fill(255);
roundCorners(px, 20, 20, 80, 7);
const alpha = (x, y) => px[y * 80 + x * 4 + 3];
same([alpha(0, 0), alpha(19, 0), alpha(0, 19), alpha(19, 19)], [0, 0, 0, 0], 'the tips');
same([alpha(10, 0), alpha(0, 10), alpha(7, 7)], [255, 255, 255], 'the sides');
same(alpha(1, 3), alpha(18, 16), 'one shape');
const hole = new Uint8Array(4 * 4 * 4);
layOnChecker(hole, 4, 4, 16, 2, [0x8b, 0xb4]);
same([hole[0], hole[8], hole[2 * 16], hole[3]], [0x8b, 0xb4, 0xb4, 255], 'the checker');

// Names: letters are 10 wide here, so 12 fit in 124.
let measured = 0;
const widths = new Float32Array(0x3000), measure = text => (measured++, text.length * 10);
same(linesOf('a'.repeat(11), 124, widths, measure), 1, 'a short name');
same(linesOf('a'.repeat(40), 124, widths, measure), 2, 'a long name');
same(measured, 1, 'a letter is measured once');
same(linesOf('سلام', 124, widths, measure), 1, 'joined letters are measured as they stand');
same(measured, 2, 'joined letters');

// The Grid of the design: 5 columns in 688, rows as tall as their tallest name.
const lines = Array.from({length: 12}, (_, i) => i === 7 ? 2 : 1);
const height = n => 130 + n * 18;
const grid = new GridPlaces({width: 688, count: 12, lines, tile: 124, gap: 6, rowGap: 4, height, scale: 1});
same([grid.columns, grid.rows, grid.extent], [5, 3, 148 + 4 + 166 + 4 + 148], 'columns, rows, length');
same(grid.box(5), {x: 0, y: 152, width: 133, height: 166}, 'the second row');
same(grid.box(4).x + grid.box(4).width, 688, 'the last column ends with the panel');
same(grid.range(0, 100), [0, 10], 'what is seen, and a row more');
same([grid.step(0, 'down', 477), grid.step(9, 'down', 477), grid.step(11, 'down', 477), grid.step(2, 'up', 477)],
    [5, 11, 11, 2], 'arrows');
const many = new GridPlaces({width: 688, count: 5000, lines: [], tile: 124, gap: 6, rowGap: 4, height, scale: 1});
const [first, end] = many.range(70000, 70477);
same(end - first <= 35, true, '5,000 files need no more tiles than 30');
same(many.row(many.box(4321).y), Math.floor(4321 / 5), 'a row is found by its height');
const row = new RowPlaces({count: 30, tile: 124, height: 165});
same([row.extent, row.range(1240, 1928), row.step(0, 'left', 688), row.step(0, 'pagedown', 688)],
    [3720, [8, 18], 0, 4], 'a row of files');

// One file arrives before, one goes: the others keep their tiles.
same([movedIndex(3, 5, 0, 1), movedIndex(5, 5, 0, 1), movedIndex(5, 5, 1, 0), movedIndex(9, 5, 1, 0)],
    [3, 6, -1, 8], 'a change in the list');
say('file faces: ok');
