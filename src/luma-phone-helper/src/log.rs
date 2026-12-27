// SPDX-License-Identifier: Apache-2.0
//! The helper's own log. It names partitions, sizes and digests of public
//! files; nothing that identifies the phone or its owner ever goes in.

use std::io::Write;
use std::sync::Mutex;
use std::time::Instant;

const LIMIT: usize = 256 * 1024;

struct Log {
    text: String,
    start: Option<Instant>,
    secret: Vec<String>,
}

static LOG: Mutex<Log> = Mutex::new(Log { text: String::new(), start: None, secret: Vec::new() });

/// A value that must never appear in the log (the serial number).
pub fn hide(value: &str) {
    if value.len() >= 4
        && let Ok(mut log) = LOG.lock()
    {
        log.secret.push(value.to_string());
    }
}

pub fn line(text: &str) {
    let Ok(mut log) = LOG.lock() else { return };
    let mut text = text.replace('\n', " ");
    for secret in &log.secret {
        text = text.replace(secret.as_str(), "<serial>");
    }
    let start = *log.start.get_or_insert_with(Instant::now);
    let entry = format!("[{:8.3}] {text}\n", start.elapsed().as_secs_f64());
    if log.text.len() + entry.len() > LIMIT {
        let cut = log.text.len() / 2;
        let cut = log.text[cut..].find('\n').map_or(log.text.len(), |n| cut + n + 1);
        log.text.drain(..cut);
    }
    log.text.push_str(&entry);
    drop(log);
    if let Ok(mut kmsg) = std::fs::OpenOptions::new().append(true).open("/dev/kmsg") {
        // One write is one message.
        let _ = kmsg.write_all(format!("luma-phone: {text}\n").as_bytes());
    }
}

pub fn text() -> String {
    LOG.lock().map(|l| l.text.clone()).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    #[test]
    fn a_serial_number_never_reaches_the_log() {
        super::hide("TESTSERIAL0001");
        super::line("usb: serial TESTSERIAL0001 ready");
        assert!(!super::text().contains("TESTSERIAL0001"));
        assert!(super::text().contains("<serial>"));
    }
}
