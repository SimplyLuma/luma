// SPDX-License-Identifier: Apache-2.0

use luma_phone_publish::catalogue::{Source, catalogue};
use luma_phone_publish::cut::{Cut, PIECE};
use luma_phone_publish::sign::{TestKey, catalogue_comment, list_comment};
use luma_phone_publish::{list_json, serve, sparse};
use std::fs::{File, read, read_to_string, write};
use std::io::BufWriter;
use std::path::{Path, PathBuf};

const HELP: &str = "\
Makes what the phone installer downloads.

  luma-phone-publish cut IMAGE --image ID --build BUILD --out DIR
                     [--piece MiB] [--level N] [--test-key FILE]
      IMAGE is raw or Android-sparse. Writes ID.img.zst and ID.chunks.json.
      Without a test key it prints the comment to sign the list with.

  luma-phone-publish recipes RECIPE... --base URL --dir DIR
      Prints the `install` object of each recipe, with the digests of the files
      in DIR, for tools/build-imager-catalog.py.

  luma-phone-publish test-catalogue RECIPE... --base URL --dir DIR --date UTC --test-key FILE
      Writes and signs DIR/catalog.json with nothing but these phones.

  luma-phone-publish test-key FILE      a new key; prints its public half
  luma-phone-publish serve DIR PORT     localhost only, with range requests
";

fn run() -> Result<(), String> {
    let mut plain = Vec::new();
    let mut named = std::collections::BTreeMap::new();
    let mut it = std::env::args().skip(1);
    while let Some(a) = it.next() {
        match a.strip_prefix("--") {
            Some(n) => drop(named.insert(n.to_string(), it.next().ok_or(format!("{a} needs a value"))?)),
            None => plain.push(a),
        }
    }
    let need = |n: &str| named.get(n).cloned().ok_or(format!("--{n} is missing"));
    let key = || -> Result<TestKey, String> { TestKey::read(&read_to_string(need("test-key")?).map_err(|e| e.to_string())?) };
    let io = |p: &Path| { let p = p.display().to_string(); move |e: std::io::Error| format!("{p}: {e}") };
    let words: Vec<&str> = plain.iter().map(String::as_str).collect();
    match words[..] {
        ["cut", image] => {
            let (id, build, out) = (need("image")?, need("build")?, PathBuf::from(need("out")?));
            let file = format!("{id}.img.zst");
            let number = |n: &str, d: u64| named.get(n).map_or(Ok(d), |v| v.parse::<u64>().map_err(|_| format!("--{n}: not a number")));
            let raw = sparse::open(File::open(image).map_err(io(Path::new(image)))?).map_err(|e| e.to_string())?;
            let packed = BufWriter::new(File::create(out.join(&file)).map_err(io(&out))?);
            let c = Cut { image: &id, build: &build, file: &file, piece: number("piece", PIECE >> 20)? << 20, level: number("level", 10)? as i32 };
            let l = c.run(raw, packed).map_err(|e| e.to_string())?;
            let json = list_json(&l);
            let name = out.join(format!("{id}.chunks.json"));
            write(&name, &json).map_err(io(&name))?;
            eprintln!("{} pieces, {} bytes packed to {}", l.chunks.len(), l.bytes, l.compressed_bytes);
            if named.contains_key("test-key") {
                let sig = out.join(format!("{id}.chunks.json.minisig"));
                write(&sig, key()?.sign(&json, &list_comment(&l))).map_err(io(&sig))?;
            } else {
                println!("{}", list_comment(&l));
            }
        }
        ["recipes", ref files @ ..] | ["test-catalogue", ref files @ ..] if !files.is_empty() => {
            let (base, dir) = (need("base")?, PathBuf::from(need("dir")?));
            let mut entries = Vec::new();
            for f in files {
                let s = Source::read(&read_to_string(f).map_err(io(Path::new(f)))?).map_err(|e| format!("{f}: {e}"))?;
                let r = s.install(&base, |n| read(dir.join(n)).map_err(io(&dir.join(n))))?;
                if words[0] == "recipes" {
                    println!("{}", serde_json::to_string_pretty(&serde_json::json!({ "id": s.phone.id, "install": r })).expect("json"));
                }
                entries.push(s.entry(&r, "available"));
            }
            if words[0] == "test-catalogue" {
                let date = need("date")?;
                let c = catalogue(&date, entries);
                let name = dir.join("catalog.json");
                write(&name, &c).map_err(io(&name))?;
                write(dir.join("catalog.json.minisig"), key()?.sign(&c, &catalogue_comment(&date))).map_err(io(&dir))?;
            }
        }
        ["test-key", file] => {
            let k = TestKey::new();
            write(file, k.secret_text()).map_err(io(Path::new(file)))?;
            println!("{}", k.public_text());
        }
        ["serve", dir, port] => serve::run(Path::new(dir), port.parse().map_err(|_| "port")?).map_err(|e| e.to_string())?,
        _ => return Err(HELP.into()),
    }
    Ok(())
}

fn main() {
    if let Err(e) = run() {
        eprintln!("{e}");
        std::process::exit(1);
    }
}
