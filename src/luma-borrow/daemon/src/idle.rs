// SPDX-License-Identifier: Apache-2.0
//! Whether this program still has a reason to run (docs/borrow/README.md, "When it runs").
use std::path::PathBuf;
use std::time::{Duration, Instant, SystemTime};

const IDLE: Duration = Duration::from_secs(600);
/// Started for another computer that is still there: it goes with that one, whose person may ask for something late. Not
/// for longer, because after a computer was switched off both can believe that the other one began.
const WITH_IT: Duration = Duration::from_secs(1200);
/// After a window was shown the two computers stay ready for each other, so that the next time is instant.
const RECENT: Duration = Duration::from_secs(30 * 24 * 3600);
const MARK: Duration = Duration::from_secs(6 * 3600);

pub struct Idle {
    /// Touched while a window is shown; luma-borrow-login.service starts this program where it is.
    used: PathBuf,
    marked: Option<Instant>,
    last: Instant,
    /// Somebody at this computer looked or asked for something, not only another computer's offer.
    here: bool,
    begun: bool,
    seen: bool,
    alone: bool,
}

impl Idle {
    pub fn new(used: PathBuf) -> Idle { Idle { used, marked: None, last: Instant::now(), here: false, begun: false, seen: false, alone: false } }

    pub fn asked(&mut self) { self.here = true; self.last = Instant::now(); }

    /// The account's first word. Another computer starts this program with its offer; without one a person here did, who
    /// only opened the list: the Shell says nothing more about that.
    pub fn begin(&mut self, offers: bool) {
        if !std::mem::replace(&mut self.begun, true) && !offers { self.here = true; }
    }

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
    pub fn over(&self) -> bool {
        let wait = match (self.here, self.seen, self.alone) { (false, _, true) => Duration::from_secs(20), (false, true, _) => WITH_IT, _ => IDLE };
        self.last.elapsed() > wait && !self.recent()
    }
}

/// The last seconds. The two computers of a pair run out at about the same time, and an offer that is still there starts
/// Borrow on the other one again: this one takes its own back, and its name stays on the bus until the other one's is gone
/// too, or it is clear that somebody there goes on.
#[derive(Default)]
pub struct End { since: Option<Instant> }

const LEAST: Duration = Duration::from_secs(5);
const MOST: Duration = Duration::from_secs(20);
/// Connect Sync doesn't answer.
const ENOUGH: Duration = Duration::from_secs(60);

impl End {
    /// Its offer is to be taken back, or is.
    pub fn near(&self) -> bool { self.since.is_some() }

    /// OVER: Idle's word. WITHDRAWN: its own offer is gone. OFFERS: another computer's is there. True: it ends now.
    pub fn now(&mut self, over: bool, withdrawn: bool, offers: bool) -> bool {
        if !over { self.since = None; return false; }
        let t = self.since.get_or_insert_with(Instant::now).elapsed();
        t > ENOUGH || withdrawn && t > if offers { MOST } else { LEAST }
    }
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
    fn who_only_looked_ends_first() {
        let (mut a, mut b) = (idle("looked"), idle("called"));
        a.begin(false);
        b.begin(true);
        for i in [&mut a, &mut b] { i.look(false, true); i.begin(false); later(i, 610); }
        assert!(a.over() && !b.over());
        b.look(false, false);
        assert!(b.over());
    }
    #[test]
    fn started_by_another_computer_it_goes_with_it() {
        let mut i = idle("woken");
        i.look(false, false);
        later(&mut i, 30);
        assert!(!i.over(), "the offer may not be there yet");
        i.look(false, true);
        assert!(!i.over());
        later(&mut i, 700);
        assert!(!i.over(), "its person may look again");
        i.look(false, false);
        assert!(i.over());
        later(&mut i, 1300);
        i.look(false, true);
        assert!(i.over());
        later(&mut i, 30);
        i.here = true;
        assert!(!i.over());
    }
    #[test]
    fn it_waits_for_the_other_one_to_end() {
        let mut e = End::default();
        assert!(!e.near() && !e.now(false, false, true) && !e.near());
        assert!(!e.now(true, false, true) && e.near());
        let later = |e: &mut End, s| e.since = Instant::now().checked_sub(Duration::from_secs(s));
        later(&mut e, 6);
        assert!(!e.now(true, true, true), "the other one is still there");
        assert!(!e.now(true, false, false), "its own offer would bring the other one back");
        later(&mut e, 61);
        assert!(e.now(true, false, true));
        later(&mut e, 6);
        assert!(e.now(true, true, false));
        later(&mut e, 21);
        assert!(e.now(true, true, true), "somebody uses it there");
        assert!(!e.now(false, true, true) && !e.near(), "somebody asks here");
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
