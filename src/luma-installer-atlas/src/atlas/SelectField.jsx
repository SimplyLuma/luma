/*
 * Copyright (C) 2026 Project Luma contributors
 * SPDX-License-Identifier: LGPL-2.1-or-later
 *
 * A select drawn in the page. A native <select> opens a window of its own, and
 * Qt 6.10's Wayland client can reposition that window with a size of 0x0 before
 * the compositor has configured it. That is a protocol error, the compositor
 * ends the viewer's connection, and the installer's window is gone. Nothing in
 * Atlas may open a popup window.
 */
import React, { useEffect, useLayoutEffect, useRef, useState } from "react";

import { listboxKey } from "../model/listbox.js";

const TYPE_PAUSE = 700;

/** options: [{ value, label }] or groups [{ label, options }]. */
export const SelectField = ({ chevron, dataFirst, describedBy, disabled, groups, id, label, messages, onChange, options, problem, value }) => {
    const sections = groups ? groups.filter(group => group.options.length) : [{ label: "", options: options || [] }];
    const all = sections.flatMap(section => section.options);
    const chosen = all.findIndex(option => option.value === value);
    const [open, setOpen] = useState(false);
    const [active, setActive] = useState(chosen);
    const [above, setAbove] = useState(false);
    const typed = useRef({ at: 0, text: "" });
    const button = useRef(null);
    const list = useRef(null);
    const optionId = index => `${id}-option-${index}`;

    const choose = index => {
        if (all[index] && index !== chosen) {
            onChange?.(all[index].value);
        }
    };
    const show = index => {
        setActive(index);
        setOpen(true);
    };

    useLayoutEffect(() => {
        if (!open || !button.current || !list.current) {
            return;
        }
        const field = button.current.getBoundingClientRect();
        const actions = document.querySelector(".install-actions")?.getBoundingClientRect();
        const bottom = actions && actions.top > field.bottom ? Math.min(actions.top, window.innerHeight) : window.innerHeight;
        setAbove(bottom - field.bottom < list.current.offsetHeight + 8 && field.top > bottom - field.bottom);
    }, [open]);

    useEffect(() => {
        if (open) {
            list.current?.querySelector("[data-active]")?.scrollIntoView({ block: "nearest" });
        }
    }, [active, open]);

    const onKeyDown = event => {
        if (event.ctrlKey || event.metaKey) {
            return;
        }
        const now = Date.now();
        const text = [...event.key].length === 1 && !event.altKey
            ? (now - typed.current.at < TYPE_PAUSE ? typed.current.text : "") + event.key
            : "";
        typed.current = { at: now, text };
        const next = listboxKey({ altKey: event.altKey, key: event.key, typed: text },
                                { active: open ? active : chosen, labels: all.map(option => option.label), open });
        if (next.handled) {
            event.preventDefault();
        }
        setActive(next.active);
        setOpen(next.open);
        if (next.choose) {
            choose(next.active);
        }
    };

    let position = -1;
    return (
        <div className="install-field select" data-invalid={problem ? "true" : undefined}
          onBlur={event => !event.currentTarget.contains(event.relatedTarget) && setOpen(false)}>
            <span id={`${id}-label`} onClick={() => button.current?.focus()}>{label}</span>
            <span className="install-select">
                <button
                  type="button"
                  id={id}
                  ref={button}
                  role="combobox"
                  disabled={disabled}
                  aria-activedescendant={open && active >= 0 ? optionId(active) : undefined}
                  aria-controls={`${id}-list`}
                  aria-describedby={describedBy}
                  aria-expanded={open}
                  aria-haspopup="listbox"
                  aria-invalid={problem ? "true" : undefined}
                  aria-labelledby={`${id}-label ${id}`}
                  data-first-control={dataFirst ? "true" : undefined}
                  data-value={value}
                  onClick={() => open ? setOpen(false) : show(Math.max(chosen, 0))}
                  onKeyDown={onKeyDown}
                >
                    <span>{all[chosen]?.label || ""}</span>
                </button>
                {chevron}
                {open && (
                    <div id={`${id}-list`} className="install-select-list" data-above={above ? "true" : undefined} ref={list}
                      role="listbox" aria-labelledby={`${id}-label`}
                      onMouseDown={event => event.preventDefault() /* the field keeps the focus */}>
                        {sections.map((section, sectionIndex) => {
                            const rows = section.options.map(option => {
                                position += 1;
                                const index = position;
                                return (
                                    <div key={option.value} id={optionId(index)} role="option" aria-selected={index === chosen}
                                      data-active={index === active ? "true" : undefined}
                                      onMouseMove={() => index !== active && setActive(index)}
                                      onClick={() => {
                                          setOpen(false);
                                          choose(index);
                                      }}>{option.label}</div>
                                );
                            });
                            return section.label
                                ? (
                                    <div key={section.label} role="group" aria-labelledby={`${id}-group-${sectionIndex}`}>
                                        <div className="install-select-group" id={`${id}-group-${sectionIndex}`}>{section.label}</div>
                                        {rows}
                                    </div>
                                )
                                : <React.Fragment key="options">{rows}</React.Fragment>;
                        })}
                    </div>
                )}
            </span>
            {messages}
        </div>
    );
};
