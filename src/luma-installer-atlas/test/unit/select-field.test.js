/* SPDX-License-Identifier: LGPL-2.1-or-later */
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { listboxKey, typeAhead } from "../../src/model/listbox.js";

const labels = ["Not used", "/ (the system)", "/boot", "/boot/efi", "/home", "/var", "swap"];
const press = (key, state, more = {}) => {
    const { active, choose, handled, open } = listboxKey({ key, typed: [...key].length === 1 ? key : "", ...more }, { active: 0, labels, open: false, ...state });
    return [open, active, choose, handled];
};

// A native popup window can end the viewer (src/atlas/SelectField.jsx).
test("no screen of the installer opens a popup window", () => {
    const root = fileURLToPath(new URL("../../src/", import.meta.url));
    const files = fs.readdirSync(root, { recursive: true }).filter(name => name.endsWith(".jsx"));
    assert.ok(files.length > 10);
    for (const name of files) {
        const code = fs.readFileSync(path.join(root, name), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
        assert.doesNotMatch(code, /<select\b|<datalist\b|type="(?:date|time|month|week|color|datetime-local)"/, name);
    }
});

test("a closed field opens on the keys a select opens on", () => {
    for (const key of ["ArrowDown", "ArrowUp", "Enter", " "]) {
        assert.deepEqual(press(key, { active: 2 }), [true, 2, false, true], key);
    }
    assert.deepEqual(press("ArrowDown", { active: -1 }), [true, 0, false, true]);
    assert.deepEqual(press("Tab", { active: 2 }), [false, 2, false, false]);
    assert.deepEqual(press("ArrowRight", { active: 2 }), [false, 2, false, true], "left and right never leave the step from here");
});

test("an open list moves within its ends, and chooses only when told", () => {
    assert.deepEqual(press("ArrowDown", { active: 1, open: true }), [true, 2, false, true]);
    assert.deepEqual(press("ArrowUp", { open: true }), [true, 0, false, true]);
    assert.deepEqual(press("End", { open: true }), [true, 6, false, true]);
    assert.deepEqual(press("PageDown", { open: true }), [true, 6, false, true]);
    assert.deepEqual(press("Home", { active: 5, open: true }), [true, 0, false, true]);
    assert.deepEqual(press("Enter", { active: 3, open: true }), [false, 3, true, true]);
    assert.deepEqual(press("Tab", { active: 3, open: true }), [false, 3, true, false], "Tab also moves on");
    assert.deepEqual(press("Escape", { active: 3, open: true }), [false, 3, false, true]);
    assert.deepEqual(press("ArrowRight", { active: 3, open: true }), [true, 3, false, true], "never leaves the step");
});

test("typing finds an option", () => {
    assert.equal(typeAhead(labels, "/", 0), 1);
    assert.equal(typeAhead(labels, "//", 1), 2, "the same letter again: the next one");
    assert.equal(typeAhead(labels, "/", 5), 1, "round the end");
    assert.equal(typeAhead(labels, "/boot/", 0), 3);
    assert.equal(typeAhead(labels, "S", 0), 6);
    assert.equal(typeAhead(labels, "x", 0), -1);
    assert.deepEqual(press("s", {}), [false, 6, true, true], "closed: chooses at once, as a select does");
    assert.deepEqual(press("s", { open: true }), [true, 6, false, true]);
    assert.deepEqual(press("x", {}), [false, 0, false, true]);
    // A space inside a typed name is part of the name.
    assert.deepEqual(press(" ", { active: 1, open: true }, { typed: "/ " }), [true, 1, false, true]);
});

test("an empty field ignores every key", () => {
    assert.deepEqual(press("Enter", { active: -1, labels: [] }), [false, -1, false, false]);
});
