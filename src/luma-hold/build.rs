fn main() {
    // the protocol descriptions become part of the program: the hold reads no files
    let d = std::env::var("CARGO_MANIFEST_DIR").unwrap() + "/proto";
    println!("cargo:rerun-if-changed=proto");
    let mut l: Vec<_> =
        std::fs::read_dir(d).unwrap().map(|e| e.unwrap().path()).filter(|p| p.extension().map(|x| x == "xml").unwrap_or(false)).collect();
    l.sort();
    let s: String = l.iter().map(|p| format!("include_str!({p:?}), ")).collect();
    std::fs::write(std::env::var("OUT_DIR").unwrap() + "/xml.rs", format!("pub const XML: &[&str] = &[{s}];")).unwrap();
}
