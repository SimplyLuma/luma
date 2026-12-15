/* SPDX-License-Identifier: LGPL-2.1-or-later */
import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";

import { compileCatalog, parsePo } from "../../po-compile.js";
import { _, catalogFor, format, ngettext, setCatalogs, setUiLanguage, uiLanguage } from "../../src/i18n.js";

const PO = `msgid ""
msgstr ""
"Language: pt_BR\\n"
"Plural-Forms: nplurals=2; plural=(n > 1);\\n"

msgid "Where should Luma live?"
msgstr "Onde o Luma deve morar?"

msgid "{count} app"
msgid_plural "{count} apps"
msgstr[0] "{count} app"
msgstr[1] "{count} apps"

#, fuzzy
msgid "Cancel"
msgstr "Cancelar"

msgid "Not yet"
msgstr ""
`;

test("catalogs compile without fuzzy or untranslated entries", () => {
    const catalog = compileCatalog(PO);
    assert.equal(catalog.language, "pt_BR");
    assert.deepEqual(Object.keys(catalog.messages).sort(), ["Where should Luma live?", "{count} app"]);
    assert.equal(parsePo(PO).length, 5);
});

test("the language changes while Atlas is open and back", () => {
    const catalog = compileCatalog(PO);
    const plural = new Function("n", `return Number(${catalog.plural})`);
    setCatalogs({ pt_BR: { ...catalog, plural } });
    assert.equal(catalogFor("pt_BR.UTF-8").language, "pt_BR");
    assert.equal(catalogFor("de_DE.UTF-8"), null);
    setUiLanguage("pt_BR.UTF-8");
    assert.equal(uiLanguage(), "pt_BR");
    assert.equal(_("Where should Luma live?"), "Onde o Luma deve morar?");
    assert.equal(format(ngettext("{count} app", "{count} apps", 1), { count: 1 }), "1 app");
    assert.equal(format(ngettext("{count} app", "{count} apps", 0), { count: 0 }), "0 app");
    assert.equal(_("Cancel"), "Cancel");
    setUiLanguage("en_US.UTF-8");
    assert.equal(_("Where should Luma live?"), "Where should Luma live?");
});

test("the shipped catalogs compile", () => {
    for (const name of fs.readdirSync(new URL("../../po", import.meta.url)).filter(n => n.endsWith(".po"))) {
        const catalog = compileCatalog(fs.readFileSync(new URL(`../../po/${name}`, import.meta.url), "utf8"));
        assert.ok(Object.keys(catalog.messages).length > 100, name);
    }
});
