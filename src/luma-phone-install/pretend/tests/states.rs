// SPDX-License-Identifier: Apache-2.0
//! The demo page shows what the engine says today, all of it.

use luma_pretend_phone::states::{record, script};

#[test]
fn the_demo_is_up_to_date() {
    let file = include_str!("../../web/page/demo/states.js");
    assert!(script(&record()) == file, "record it again: cargo run -p luma-pretend-phone --features bench --bin states -- web/page/demo");
}

#[test]
fn people_read_sentences() {
    for e in record().states {
        for (label, v) in &e.frames {
            for part in ["status", "question", "outcome"] {
                for k in ["now", "on_phone", "text", "what", "todo", "phone"] {
                    let Some(t) = v[part][k].as_str().filter(|t| !t.is_empty()) else { continue };
                    assert!(t.ends_with(['.', ':']) && !t.contains('!') && !t.contains("  ") && !t.contains(".."), "{} {label}: {t}", e.name);
                }
            }
        }
    }
}
