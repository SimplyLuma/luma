/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * What a key does in a closed or open select field: the behaviour of a native
 * select, without its popup window (src/atlas/SelectField.jsx says why).
 */

const PAGE = 10;
const clamp = (index, count) => Math.max(0, Math.min(count - 1, index));

/** The option typed text leads to: the next match for one letter (or the same
 * letter again), otherwise the first option starting with the text; -1 if none. */
export const typeAhead = (labels, text, from) => {
    const wanted = text.toLocaleLowerCase();
    const again = [...wanted].every(letter => letter === wanted[0]);
    const needle = again ? wanted[0] : wanted;
    const start = again ? from + 1 : Math.max(from, 0);
    for (let step = 0; step < labels.length; step++) {
        const index = (start + step) % labels.length;
        if (labels[index].toLocaleLowerCase().startsWith(needle)) {
            return index;
        }
    }
    return -1;
};

/**
 * @param {{ key: string, altKey?: boolean, typed: string }} event  typed: the text typed so far, this key included
 * @param {{ open: boolean, active: number, labels: Array<string> }} state
 * @returns {{ open: boolean, active: number, choose: boolean, handled: boolean }}
 */
export const listboxKey = ({ altKey = false, key, typed = "" }, { active, labels, open }) => {
    const stay = { active, choose: false, handled: false, open };
    const count = labels.length;
    if (!count) {
        return stay;
    }
    const at = Math.max(active, 0);
    const letter = [...key].length === 1 && (key !== " " || typed.length > 1);
    // Left and right move between the steps; not from inside a select.
    const sideways = key === "ArrowLeft" || key === "ArrowRight";
    if (!open) {
        if (["ArrowDown", "ArrowUp", "Enter", " "].includes(key) && !letter) {
            return { active: at, choose: false, handled: true, open: true };
        }
        const found = letter ? typeAhead(labels, typed, active) : -1;
        // As a native select: typing chooses at once while the list is closed.
        return letter ? { active: found < 0 ? active : found, choose: found >= 0 && found !== active, handled: true, open } : { ...stay, handled: sideways };
    }
    const moves = { ArrowDown: at + 1, ArrowUp: at - 1, End: count - 1, Home: 0, PageDown: at + PAGE, PageUp: at - PAGE };
    if (altKey && (key === "ArrowUp" || key === "ArrowDown") || !letter && (key === "Enter" || key === " ")) {
        return { active: at, choose: true, handled: true, open: false };
    }
    if (key in moves) {
        return { active: clamp(moves[key], count), choose: false, handled: true, open };
    }
    if (key === "Escape") {
        return { active, choose: false, handled: true, open: false };
    }
    if (key === "Tab") {
        // Choose and move on, so focus is never left inside a closed list.
        return { active: at, choose: true, handled: false, open: false };
    }
    if (letter) {
        const found = typeAhead(labels, typed, at);
        return { active: found < 0 ? at : found, choose: false, handled: true, open };
    }
    return { ...stay, handled: sideways };
};
