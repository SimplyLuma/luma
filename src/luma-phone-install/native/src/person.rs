// SPDX-License-Identifier: Apache-2.0
//! The person: at a terminal, or behind Luma Imager.
//!
//! With `--json` each line on standard output is one object with exactly one
//! of the keys `status`, `question`, `log`, `outcome`; standard input takes
//! `yes`, `no` and `stop`.

use luma_phone_install::host::Person;
use luma_phone_install::words::{Question, Status, Step, StopMeans, time_left};
use serde_json::json;
use std::cell::{Cell, RefCell};
use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, channel};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

pub struct Terminal {
    json: bool,
    yes: bool,
    verbose: bool,
    start: Instant,
    answers: Mutex<Receiver<bool>>,
    stop: Arc<AtomicBool>,
    last: RefCell<Option<Step>>,
    last_line: Cell<Instant>,
}

pub fn line(json: bool, value: serde_json::Value) {
    if json {
        println!("{value}");
        let _ = std::io::stdout().flush();
    }
}

impl Terminal {
    pub fn new(json: bool, yes: bool, verbose: bool) -> Terminal {
        let (tx, answers) = channel();
        let stop = Arc::new(AtomicBool::new(false));
        let theirs = stop.clone();
        std::thread::spawn(move || {
            for l in std::io::stdin().lock().lines().map_while(Result::ok) {
                match l.trim().to_lowercase().as_str() {
                    "stop" => theirs.store(true, Ordering::Relaxed),
                    "yes" | "y" => drop(tx.send(true)),
                    _ => drop(tx.send(false)),
                }
            }
        });
        Terminal { json, yes, verbose, start: Instant::now(), answers: Mutex::new(answers), stop, last: RefCell::default(), last_line: Cell::new(Instant::now()) }
    }
}

fn megabytes(n: u64) -> String {
    format!("{:.0} MB", n as f64 / 1e6)
}

impl Person for Terminal {
    fn show(&self, s: &Status) {
        line(self.json, json!({ "status": s }));
        if self.json {
            return;
        }
        if self.last.replace(Some(s.step)) != Some(s.step) {
            println!("\n{}\n  {}", s.title, s.now);
            if let Some(p) = &s.on_phone {
                println!("  On the phone: {p}");
            }
            if s.stop == StopMeans::NothingChanged {
                println!("  (stop + Enter ends it; nothing has been changed)");
            }
        }
        if let Some(p) = s.progress.filter(|p| p.done == p.total || self.last_line.get().elapsed() > Duration::from_secs(1)) {
            self.last_line.set(Instant::now());
            let left = p.seconds_left.filter(|_| p.done < p.total).map(|s| format!(" · {}", time_left(s))).unwrap_or_default();
            println!("  {} of {}{left}", megabytes(p.done), megabytes(p.total));
        }
    }

    async fn ask(&self, q: &Question) -> bool {
        line(self.json, json!({ "question": q }));
        if !self.json {
            print!("\n{}\n  {}\n  yes = {}, no = {}: ", q.title, q.text, q.yes, q.no);
            let _ = std::io::stdout().flush();
        }
        if self.yes {
            return true;
        }
        let answers = self.answers.lock().expect("answers");
        // Whatever was typed before the question isn't its answer.
        while answers.try_recv().is_ok() {}
        loop {
            match answers.recv_timeout(Duration::from_millis(200)) {
                Ok(a) => return a,
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) if !self.wants_to_stop() => (),
                Err(_) => return false,
            }
        }
    }

    fn wants_to_stop(&self) -> bool {
        self.stop.load(Ordering::Relaxed)
    }

    fn log(&self, l: &str) {
        line(self.json, json!({ "log": l }));
        if self.verbose {
            eprintln!("  [{:7.2}] {l}", self.start.elapsed().as_secs_f64());
        }
    }

    fn now(&self) -> Duration {
        self.start.elapsed()
    }

    async fn sleep(&self, time: Duration) {
        std::thread::sleep(time);
    }
}
