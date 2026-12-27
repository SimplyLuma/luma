// SPDX-License-Identifier: Apache-2.0
//! The safety rule in the source itself: one module opens partitions for
//! writing, and the helper can't reach the installed Luma's short list.

use std::fs;
use std::path::Path;

fn source(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("src").join(name);
    let text = fs::read_to_string(path).unwrap();
    text.split("#[cfg(test)]").next().unwrap().to_string()
}

#[test]
fn only_the_guard_opens_partitions() {
    for entry in fs::read_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("src")).unwrap() {
        let name = entry.unwrap().file_name().into_string().unwrap();
        if name == "bin" || name == "guard.rs" {
            continue;
        }
        let text = source(&name);
        for word in ["/dev/disk", "/dev/block", "by-partlabel", "\"/dev/sd"] {
            assert!(!text.contains(word), "{name} names a partition's device ({word})");
        }
        // What else is opened for writing, by hand: endpoints, the screen,
        // the window onto userdata, and files of the installed system.
        for word in [".write(true)", ".write(!", ".append(true)"] {
            for (at, _) in text.match_indices(word) {
                let rest = &text[at..];
                let open = rest.find("open(").expect("opened somewhere");
                let what: String = rest[open..].chars().take(40).collect();
                let known = [
                    "ep0",
                    "ep1",
                    "ep2",
                    "/dev/fb0",
                    "/dev/tty0",
                    "/dev/null",
                    "/dev/kmsg",
                    "open(&path)?",
                    "open(&new)?",
                    "open(one)",
                ];
                assert!(known.iter().any(|k| what.contains(k)), "{name}: {what}");
            }
        }
    }
}

#[test]
fn the_helper_cannot_open_a_boot_slot_or_the_flags() {
    for name in ["commands.rs", "install.rs", "place.rs", "android.rs", "journal.rs", "bin/luma-phone-helper.rs"] {
        let text = source(name);
        for word in ["SlotDoor", "boot_slot", "slot_flags", "boot_unit", "crate::boot", "::boot::"] {
            assert!(!text.contains(word), "{name} uses {word}");
        }
    }
}

#[test]
fn all_unsafe_code_is_in_one_file() {
    for entry in fs::read_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("src")).unwrap() {
        let name = entry.unwrap().file_name().into_string().unwrap();
        if name != "bin" && name != "sys.rs" {
            assert!(!source(&name).contains("unsafe {"), "{name}");
        }
    }
}
