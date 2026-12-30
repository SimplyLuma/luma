// SPDX-License-Identifier: Apache-2.0
//! The viewer's keymap: it sends names, this computer compiles them. Unknown names: "us".
use std::ffi::{c_char, c_int, c_void, CStr, CString};

use luma_borrow_proto::Keymap;

#[repr(C)]
struct Names { rules: *const c_char, model: *const c_char, layout: *const c_char, variant: *const c_char, options: *const c_char }

#[link(name = "xkbcommon")]
extern "C" {
    fn xkb_context_new(flags: c_int) -> *mut c_void;
    fn xkb_context_unref(c: *mut c_void);
    fn xkb_context_set_log_level(c: *mut c_void, level: c_int);
    fn xkb_keymap_new_from_names(c: *mut c_void, n: *const Names, flags: c_int) -> *mut c_void;
    fn xkb_keymap_get_as_string(k: *mut c_void, format: c_int) -> *mut c_char;
    fn xkb_keymap_unref(k: *mut c_void);
}
const NO_ENVIRONMENT_NAMES: c_int = 2;

/// Layout names are words; anything else (a path, an include) is not passed on.
fn plain(s: &str) -> bool { s.chars().all(|c| c.is_ascii_alphanumeric() || "_-+,:()".contains(c)) }

/// xkb v1 text.
pub fn compile(k: &Keymap) -> Option<String> {
    let fields = [k.rules.as_str(), k.model.as_str(), k.layout.as_str(), k.variant.as_str(), k.options.as_str()];
    let us = ["evdev", "pc105", "us", "", ""];
    if fields.iter().all(|f| plain(f)) && !k.layout.as_str().is_empty() { text(fields).or_else(|| text(us)) } else { text(us) }
}

fn text(f: [&str; 5]) -> Option<String> {
    let c: Vec<CString> = f.iter().map(|s| CString::new(*s).ok()).collect::<Option<_>>()?;
    // SAFETY: the strings outlive the calls; each object is released once; libxkbcommon copies what it keeps.
    unsafe {
        let ctx = xkb_context_new(NO_ENVIRONMENT_NAMES);
        if ctx.is_null() { return None; }
        xkb_context_set_log_level(ctx, 0);
        let n = Names { rules: c[0].as_ptr(), model: c[1].as_ptr(), layout: c[2].as_ptr(), variant: c[3].as_ptr(), options: c[4].as_ptr() };
        let map = xkb_keymap_new_from_names(ctx, &n, 0);
        let mut out = None;
        if !map.is_null() {
            let s = xkb_keymap_get_as_string(map, 1);
            if !s.is_null() { out = CStr::from_ptr(s).to_str().ok().map(str::to_owned); libc::free(s as *mut _); }
            xkb_keymap_unref(map);
        }
        xkb_context_unref(ctx);
        out
    }
}

#[cfg(test)]
mod tests {
    use luma_borrow_proto::Text;
    #[test]
    fn names_only() {
        let map = |l: &str| super::compile(&luma_borrow_proto::Keymap { rules: Text::new("evdev"), layout: Text::new(l), ..Default::default() }).unwrap();
        let (us, de) = (map("us"), map("de"));
        assert_ne!(us, de);
        for bad in ["../../etc/passwd", "nosuchlayout", "%S/us", ""] { assert_eq!(map(bad), us, "{bad}"); }
    }
}
