// SPDX-License-Identifier: Apache-2.0
//! A small web server for tests: files of one directory on localhost, with
//! range requests, which Python's own test server doesn't do.

use std::fs::File;
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::net::{TcpListener, TcpStream};
use std::path::Path;

pub fn run(dir: &Path, port: u16) -> io::Result<()> {
    let dir = dir.canonicalize()?;
    let l = TcpListener::bind(("127.0.0.1", port))?;
    eprintln!("http://localhost:{}/", l.local_addr()?.port());
    for c in l.incoming() {
        let (c, dir) = (c?, dir.clone());
        std::thread::spawn(move || drop(connection(c, &dir)));
    }
    Ok(())
}

fn connection(c: TcpStream, dir: &Path) -> io::Result<()> {
    c.set_nodelay(true)?;
    let mut out = c.try_clone()?;
    let mut lines = BufReader::new(c).lines();
    loop {
        let Some(first) = lines.next() else { return Ok(()) };
        let first = first?;
        let mut range = None;
        for l in lines.by_ref() {
            let l = l?;
            if l.is_empty() {
                break;
            }
            if let Some(v) = l.to_ascii_lowercase().strip_prefix("range: bytes=") {
                range = v.split_once('-').and_then(|(a, b)| Some((a.parse::<u64>().ok()?, b.trim().parse::<u64>().ok()?)));
            }
        }
        let path = first.split(' ').nth(1).unwrap_or("/").split('?').next().unwrap_or("/");
        let mut file = dir.join(path.trim_start_matches('/')).canonicalize().ok().filter(|p| p.starts_with(dir));
        if file.as_ref().is_some_and(|p| p.is_dir()) {
            if !path.ends_with('/') {
                write!(out, "HTTP/1.1 301 Moved Permanently\r\nLocation: {path}/\r\nContent-Length: 0\r\n\r\n")?;
                continue;
            }
            file = file.map(|p| p.join("index.html"));
        }
        let Some(mut f) = file.as_ref().and_then(|p| File::open(p).ok()).filter(|f| f.metadata().is_ok_and(|m| m.is_file())) else {
            write!(out, "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")?;
            continue;
        };
        let kind = match file.as_ref().and_then(|p| p.extension()).and_then(|e| e.to_str()) {
            Some("html") => "text/html; charset=utf-8",
            Some("js") => "text/javascript",
            Some("wasm") => "application/wasm",
            Some("json") => "application/json",
            _ => "application/octet-stream",
        };
        let size = f.metadata()?.len();
        let (status, at, len) = match range {
            Some((a, b)) if a <= b && b < size => (format!("206 Partial Content\r\nContent-Range: bytes {a}-{b}/{size}"), a, b - a + 1),
            Some(_) => {
                write!(out, "HTTP/1.1 416 Range Not Satisfiable\r\nContent-Length: 0\r\n\r\n")?;
                continue;
            }
            None => ("200 OK".into(), 0, size),
        };
        write!(out, "HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {len}\r\nAccept-Ranges: bytes\r\nCache-Control: no-store\r\n\r\n")?;
        f.seek(SeekFrom::Start(at))?;
        io::copy(&mut f.take(len), &mut out)?;
    }
}
