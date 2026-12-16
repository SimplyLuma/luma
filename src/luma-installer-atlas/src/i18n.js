/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * Atlas's translations. The catalogs (po/<lang>.po) are compiled into the
 * bundle by build.js, so the language can change while Atlas is open: step 1
 * calls setUiLanguage() and the app root re-renders with the new text.
 * Works without cockpit, so the model's unit tests run under plain node.
 */
let catalogs = {};
let cockpitApi = null;
let active = { language: "en", messages: {}, plural: n => (n === 1 ? 0 : 1) };
const listeners = new Set();

const lookup = (key) => active.messages[key];

export const N_ = text => text;

export const _ = (text) => {
    const found = lookup(text);
    return (found && found[0]) || text;
};

export const C_ = (context, text) => {
    const found = lookup(context + "\u0004" + text);
    return (found && found[0]) || text;
};

export const ngettext = (one, many, count) => {
    const found = lookup(one);
    const index = Number(active.plural(count));
    if (found && found[index]) {
        return found[index];
    }
    return count === 1 ? one : many;
};

/* "pt_BR.UTF-8" -> the catalog for pt_BR, else pt, else none. */
export const catalogFor = (localeId) => {
    const name = (localeId || "").split(/[.@]/)[0];
    return catalogs[name] || catalogs[name.split("_")[0]] || null;
};

/* The compiled catalogs and, in the installer, cockpit (whose gettext
 * anaconda-webui's own strings use). */
export const setCatalogs = (compiled, cockpit = null) => {
    catalogs = compiled || {};
    cockpitApi = cockpit;
};

export const uiLanguage = () => active.language;

export const setUiLanguage = (localeId) => {
    const cockpit = cockpitApi;
    const catalog = catalogFor(localeId);
    const language = catalog ? catalog.language : "en";
    if (language === active.language) {
        return language;
    }
    active = catalog || { language: "en", messages: {}, plural: n => (n === 1 ? 0 : 1) };
    if (cockpit) {
        // Strings from anaconda-webui's own code go through cockpit.gettext.
        cockpit.locale(null);
        if (catalog) {
            const po = { "": { language: catalog.language, "plural-forms": catalog.plural } };
            for (const [key, forms] of Object.entries(catalog.messages)) {
                po[key] = [null, ...forms];
            }
            cockpit.locale(po);
        }
    }
    if (typeof document !== "undefined") {
        document.documentElement.setAttribute("lang", language.replace("_", "-"));
    }
    listeners.forEach(listener => listener());
    return language;
};

/* For useSyncExternalStore(subscribeUiLanguage, uiLanguage) in the app root. */
export const subscribeUiLanguage = (listener) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
};

/* format(_("Install on {drive}"), { drive: name }): named placeholders, so a
 * translation can put them in any order. */
export const format = (text, values) =>
    text.replace(/\{(\w+)\}/g, (match, name) => (name in values ? String(values[name]) : match));
