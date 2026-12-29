// SPDX-License-Identifier: Apache-2.0
//! Whether this program still has a reason to run (docs/borrow/README.md, "When it runs").
use std::path::PathBuf;
use std::time::{Duration, Instant, SystemTime};

const IDLE: Duration = Duration::from_secs(600);
/// After a window was shown the two computers stay ready for each other, so that the next time is instant.
const RECENT: Duration = Duration::from_secs(30 * 24 * 3600);
const MARK: Duration = Duration::from_secs(6 * 3600);

pub struct Idle {
    /// Touched while a window is shown; luma-borrow-login.service starts this program where it is.
    used: PathBuf,
    marked: Option<Instant>,
    last: Instant,
    /// Somebody at this computer asked for something, not only another computer's offer.
    here: bool,
    seen: bool,
    alone: bool,
}

impl Idle {
    pub fn new(used: PathBuf) -> Idle { Idle { used, marked: None, last: Instant::now(), here: false, seen: false, alone: false } }

    pub fn asked(&mut self) { self.here = true; self.last = Instant::now(); }

    /// SHOWN: a window is lent or borrowed. OFFERS: another computer of the account offers itself.
    pub fn look(&mut self, shown: bool, offers: bool) {
        self.seen |= offers;
        self.alone = self.seen && !offers;
        if !shown { return; }
        self.last = Instant::now();
        if self.marked.map_or(true, |t| t.elapsed() > MARK) {
            let _ = self.used.parent().map(std::fs::create_dir_all);
            if let Err(e) = std::fs::write(&self.used, "") { log::warn!("{}: {e}", self.used.display()); }
            self.marked = Some(Instant::now());
        }
    }

    fn recent(&self) -> bool {
        let at = std::fs::metadata(&self.used).and_then(|m| m.modified());
        at.is_ok_and(|t| SystemTime::now().duration_since(t).map_or(true, |d| d < RECENT))
    }

    /// Started for another computer that has gone again: at once. Else after ten minutes of nothing.
    pub fn over(&self) -> bool { (self.last.elapsed() > IDLE || self.alone && !self.here && self.last.elapsed() > Duration::from_secs(20)) && !self.recent() }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn idle(name: &str) -> Idle {
        let f = std::env::temp_dir().join(format!("luma-borrow-idle-{}-{name}", std::process::id()));
        let _ = std::fs::remove_file(&f);
        Idle::new(f)
    }
    fn later(i: &mut Idle, s: u64) { i.last = Instant::now().checked_sub(Duration::from_secs(s)).unwrap(); }

    #[test]
    fn never_used_it_ends() {
        let mut i = idle("never");
        i.asked();
        i.look(false, true);
        later(&mut i, 590);
        assert!(!i.over());
        later(&mut i, 610);
        assert!(i.over());
    }
    #[test]
    fn started_by_another_computer_it_goes_with_it() {
        let mut i = idle("woken");
        i.look(false, false);
        later(&mut i, 30);
        assert!(!i.over(), "the offer may not be there yet");
        i.look(false, true);
        assert!(!i.over());
        i.look(false, false);
        assert!(i.over());
        i.here = true;
        assert!(!i.over());
    }
    #[test]
    fn used_it_stays() {
        let mut i = idle("used");
        i.look(true, true);
        i.look(false, false);
        later(&mut i, 7000);
        assert!(!i.over());
        std::fs::remove_file(&i.used).unwrap();
        assert!(i.over());
    }
}
