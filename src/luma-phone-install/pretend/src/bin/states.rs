// SPDX-License-Identifier: Apache-2.0
//! `states DIR`: writes what `web/page/demo` shows (states.js) and the same as
//! a list to read (states.md).

fn main() {
    let dir = std::path::PathBuf::from(std::env::args().nth(1).expect("states DIR"));
    let all = luma_pretend_phone::states::record();
    std::fs::write(dir.join("states.js"), luma_pretend_phone::states::script(&all)).expect("states.js");
    std::fs::write(dir.join("states.md"), luma_pretend_phone::states::list(&all)).expect("states.md");
}
