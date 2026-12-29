// SPDX-License-Identifier: MPL-2.0
//! Vitals events: one structured journal entry per change; `journalctl -t luma-vitals` shows them.
use serde_json::Value;
use std::io::Write;
use std::os::unix::net::UnixDatagram;

const SOCKET: &str = "/run/systemd/journal/socket";

/// The JSON the Python guards wrote: a space after every comma and colon.
struct Spaced;
impl serde_json::ser::Formatter for Spaced {
    fn begin_array_value<W: ?Sized + Write>(&mut self, w: &mut W, first: bool) -> std::io::Result<()> {
        if first { Ok(()) } else { w.write_all(b", ") }
    }
    fn begin_object_key<W: ?Sized + Write>(&mut self, w: &mut W, first: bool) -> std::io::Result<()> {
        if first { Ok(()) } else { w.write_all(b", ") }
    }
    fn begin_object_value<W: ?Sized + Write>(&mut self, w: &mut W) -> std::io::Result<()> { w.write_all(b": ") }
}

pub fn json(value: &Value) -> String {
    let mut out = Vec::new();
    let mut to = serde_json::Serializer::with_formatter(&mut out, Spaced);
    serde::Serialize::serialize(value, &mut to).expect("a Value is always JSON");
    String::from_utf8(out).expect("JSON is UTF-8")
}

/// One field in the journal's native protocol; the length form carries any text, line breaks included.
fn field(entry: &mut Vec<u8>, name: &str, value: &str) {
    entry.extend_from_slice(name.as_bytes());
    if value.contains('\n') {
        entry.push(b'\n');
        entry.extend_from_slice(&(value.len() as u64).to_le_bytes());
    } else {
        entry.push(b'=');
    }
    entry.extend_from_slice(value.as_bytes());
    entry.push(b'\n');
}

pub struct Log { pub unit: &'static str }

impl Log {
    pub fn event(&self, priority: u8, kind: &str, message: &str, details: Value) {
        let details = json(&details);
        if std::env::var("LUMA_VITALS_LOG").as_deref() != Ok("stderr") {
            let mut entry = Vec::with_capacity(256);
            for (name, value) in [("MESSAGE", message), ("SYSLOG_IDENTIFIER", "luma-vitals"), ("PRIORITY", &priority.to_string()),
                ("LUMA_VITALS_KIND", kind), ("LUMA_VITALS_UNIT", self.unit), ("LUMA_VITALS_DETAILS", &details)] {
                field(&mut entry, name, value);
            }
            if UnixDatagram::unbound().and_then(|s| s.send_to(&entry, SOCKET)).is_ok() { return; }
        }
        let _ = writeln!(std::io::stderr(), "<{priority}>{kind}: {message} {details}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json as j;

    #[test]
    fn details_read_like_the_python_guards() {
        assert_eq!(json(&j!({"b": [[2.0, 3]], "a": null, "c": true})), r#"{"a": null, "b": [[2.0, 3]], "c": true}"#);
    }

    #[test]
    fn a_line_break_cannot_add_a_field() {
        let mut entry = Vec::new();
        field(&mut entry, "MESSAGE", "one\nPRIORITY=0");
        assert_eq!(entry, [b"MESSAGE\n".as_slice(), &14u64.to_le_bytes(), b"one\nPRIORITY=0\n"].concat());
    }
}
