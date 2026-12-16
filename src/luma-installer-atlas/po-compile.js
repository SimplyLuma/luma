/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * Compiles po/<lang>.po into one ES module for the bundle:
 * export default { pt_BR: { language, plural, messages: { [ctxt\u0004]msgid: [msgstr, ...] } } }.
 * Fuzzy and untranslated entries are left out, as msgfmt does.
 */
import fs from "node:fs";
import path from "node:path";

const unquote = (line) => JSON.parse(line.slice(line.indexOf('"')));

export const parsePo = (text) => {
    const entries = [];
    let entry = null;
    let field = null;
    const finish = () => {
        if (entry && entry.msgid !== undefined) {
            entries.push(entry);
        }
        entry = null;
        field = null;
    };
    for (const raw of text.split("\n")) {
        const line = raw.trim();
        if (line === "") {
            finish();
            continue;
        }
        if (line.startsWith("#~")) {
            continue;
        }
        entry = entry || { flags: [], msgstr: [] };
        if (line.startsWith("#,")) {
            entry.flags.push(...line.slice(2).split(",").map(flag => flag.trim()));
        } else if (line.startsWith("#")) {
            continue;
        } else if (line.startsWith('"')) {
            if (field && field.startsWith("msgstr[")) {
                entry.msgstr[Number(field.slice(7, -1))] += unquote(line);
            } else if (field === "msgstr") {
                entry.msgstr[0] += unquote(line);
            } else if (field) {
                entry[field] += unquote(line);
            }
        } else {
            const keyword = line.split(/\s/, 1)[0];
            field = keyword;
            if (keyword === "msgstr") {
                entry.msgstr[0] = unquote(line);
            } else if (keyword.startsWith("msgstr[")) {
                entry.msgstr[Number(keyword.slice(7, -1))] = unquote(line);
            } else {
                entry[keyword] = unquote(line);
            }
        }
    }
    finish();
    return entries;
};

export const compileCatalog = (text) => {
    const entries = parsePo(text);
    const header = entries.find(entry => entry.msgid === "" && !entry.msgctxt);
    const headerText = header ? header.msgstr[0] : "";
    const language = (headerText.match(/^Language: *(\S+)/m) || [])[1];
    const plural = (headerText.match(/plural=([^;\n]+)/) || [])[1] || "n != 1";
    if (!language || !/^[\sn0-9!=<>&|?:%()]+$/.test(plural)) {
        throw new Error("catalog without a Language header or with an unexpected plural rule");
    }
    const messages = {};
    for (const entry of entries) {
        if (entry.msgid === "" || entry.flags.includes("fuzzy") || !entry.msgstr.every(Boolean)) {
            continue;
        }
        const key = entry.msgctxt !== undefined ? entry.msgctxt + "\u0004" + entry.msgid : entry.msgid;
        messages[key] = entry.msgstr;
    }
    return { language, plural, messages };
};

/* The module source for every po/*.po in dir. */
export const translationsModule = (dir) => {
    const parts = [];
    const files = fs.existsSync(dir) ? fs.readdirSync(dir).filter(name => name.endsWith(".po") && !name.startsWith(".")).sort() : [];
    for (const name of files) {
        const { language, plural, messages } = compileCatalog(fs.readFileSync(path.join(dir, name), "utf8"));
        parts.push(`${JSON.stringify(language)}: { language: ${JSON.stringify(language)}, ` +
            `plural: n => Number(${plural}), messages: ${JSON.stringify(messages)} }`);
    }
    return `export default {\n${parts.join(",\n")}\n};\n`;
};
