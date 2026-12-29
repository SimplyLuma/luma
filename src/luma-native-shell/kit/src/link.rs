//! The link to the shell: the pipe it started the piece with, one JSON object a line, both ways.
//! No bus name, no socket on the disk: nobody else can speak to a piece, or pretend to be one.
use serde_json::Value;
use std::io::{Read, Write};

#[derive(Default)]
pub struct Link {
    rest: Vec<u8>,
}

impl Link {
    /// What has arrived. `None`: the shell is gone, and so is the piece's reason to be.
    pub fn read(&mut self) -> Option<Vec<Value>> {
        let mut chunk = [0u8; 16384];
        let n = std::io::stdin().read(&mut chunk).ok()?;
        if n == 0 {
            return None;
        }
        self.rest.extend_from_slice(&chunk[..n]);
        Some(self.take())
    }

    fn take(&mut self) -> Vec<Value> {
        let Some(end) = self.rest.iter().rposition(|b| *b == b'\n') else { return vec![] };
        let lines: Vec<u8> = self.rest.drain(..=end).collect();
        lines.split(|b| *b == b'\n').filter(|l| !l.is_empty()).filter_map(|l| serde_json::from_slice(l).ok()).collect()
    }

    pub fn send(message: Value) {
        let mut line = message.to_string();
        if std::env::var_os("LUMA_PIECE_DEBUG").is_some() {
            eprintln!("piece {:.0} says {line}", crate::motion::now_ms());
        }
        line.push('\n');
        let _ = std::io::stdout().lock().write_all(line.as_bytes());
        let _ = std::io::stdout().flush();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_message_may_come_in_pieces() {
        let mut link = Link::default();
        link.rest.extend(b"{\"t\":\"a\"}\nnot json\n{\"t\":");
        assert_eq!(link.take(), vec![serde_json::json!({"t": "a"})]);
        link.rest.extend(b"\"b\"}\n");
        assert_eq!(link.take(), vec![serde_json::json!({"t": "b"})]);
    }
}
