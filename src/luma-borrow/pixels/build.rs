// SPDX-License-Identifier: Apache-2.0
fn main() {
    let files = ["pool.c", "encode.c"];
    cc::Build::new().files(files).std("c11").opt_level(3).warnings(false).compile("luma-borrow-pixels");
    for f in files.iter().chain(&["common.h", "luma-borrow-pixels.h"]) {
        println!("cargo:rerun-if-changed={f}");
    }
    // After the static library, which needs them.
    println!("cargo:rustc-link-lib=zstd");
    println!("cargo:rustc-link-lib=turbojpeg");
}
