//! `swapd login NAME [instead]`: what pkg/luma-hold-session runs for the length of a sign-in, and what the controller tells it. A line each:
//! "ok" the desktop is there | "error WHY" it isn't, and what was begun is taken back | "well" a minute went by without a fall | "over" the person signed out |
//! "over fault" Prairie fell again and again, or the apps were lost with the hold twice | "over fault NAME" a Mod's desktop did: its own fault, not the hold's.
//! "instead": NAME is the way back, not what the person chose. "error skipped": it failed twice, see `Failed`.
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

/// How long a sign-in waits for its desktop. One that hangs, or a service manager that doesn't answer, keeps nobody before a dark screen: the usual session comes then.
pub fn patience(name: &str) -> Duration {
    Duration::from_secs(if name == "prairie" { 60 } else { 90 })
}
/// The controller doesn't accept a desktop this short before the end of that: its word would come too late.
pub const LAST: Duration = Duration::from_secs(2);
/// For the controller to be there at all, and to say so.
const THERE: Duration = Duration::from_secs(1);
/// For what was begun to be taken back, when nobody waits for it any more.
const BACK: Duration = Duration::from_secs(5);

fn line(r: &mut BufReader<UnixStream>, wait: Option<Duration>) -> String {
    let mut o = String::new();
    let _ = r.get_ref().set_read_timeout(wait);
    let _ = r.read_line(&mut o);
    o.trim_end().into()
}
/// It was started a moment ago, and "started" isn't "listening".
fn reach(path: &Path) -> Option<UnixStream> {
    let t = Instant::now();
    loop {
        match UnixStream::connect(path) {
            Ok(s) => return Some(s),
            Err(_) if t.elapsed() < THERE => std::thread::sleep(Duration::from_millis(50)),
            Err(_) => return None,
        }
    }
}
pub fn login(path: &Path, words: &str, wait: Duration, out: &mut impl Write) {
    let mut say = |l: &str| {
        let _ = writeln!(out, "{l}");
        let _ = out.flush();
    };
    let Some(mut s) = reach(path) else { return say("error no answer") };
    let _ = writeln!(s, "login {words}");
    let mut r = BufReader::new(s);
    // it says at once that it is there
    let mut o = line(&mut r, Some(THERE));
    if o == "here" {
        o = line(&mut r, Some(wait));
        if o.is_empty() {
            // the controller hears it, and says when nothing is left that the usual session could meet; but one that hangs says nothing
            let _ = r.get_ref().shutdown(std::net::Shutdown::Write);
            if line(&mut r, Some(BACK)).starts_with("ok") {
                line(&mut r, Some(BACK));
            }
            o = "error it took too long".into()
        }
    } else if o.is_empty() {
        o = "error no answer".into()
    }
    say(&o);
    if !o.starts_with("ok") {
        return;
    }
    while o.starts_with("ok") {
        loop {
            o = line(&mut r, None);
            if o.is_empty() {
                break;
            }
            say(&o);
            if o.starts_with("over") {
                return;
            }
        }
        // the controller may be started anew under a session that goes on: only its word ends this one
        for _ in 0..200 {
            std::thread::sleep(Duration::from_millis(100));
            let Ok(mut s) = UnixStream::connect(path) else { continue };
            let _ = writeln!(s, "login {words} resume");
            r = BufReader::new(s);
            o = line(&mut r, None);
            if !o.is_empty() {
                break;
            }
        }
    }
    say("over fault")
}

/// Sign-ins in a row at which a Mod's desktop didn't start, or fell again and again: a line each with the version of Luma. After `SKIP` of them Prairie comes at
/// once, and the desktop stays the one the person chose. Everybody can read it: Mods asks whether to try again. Gone when the person changes to that desktop or
/// switches the hold on, and when it is turned on anew or updated (session_trial.py in luma-mods); the ones of another Luma don't count.
pub struct Failed(Option<PathBuf>, String);
pub const SKIP: usize = 2;
impl Failed {
    pub fn of(dir: &Path, uid: u32, name: &str, version: &str) -> Failed {
        // the name is what somebody wrote into the socket; Prairie is never left out
        let ok = !name.is_empty() && name.len() < 32 && name != "prairie" && name.bytes().all(|b| b.is_ascii_lowercase() || b == b'-');
        Failed(ok.then(|| dir.join(format!("{uid}.failed-{name}"))), format!("version {version}"))
    }
    pub fn count(&self) -> usize {
        let l = self.0.as_ref().and_then(|p| std::fs::read_to_string(p).ok()).unwrap_or_default();
        l.lines().filter(|l| *l == self.1).count()
    }
    pub fn set(&self, n: usize) {
        let Some(p) = &self.0 else { return };
        let r = if n > 0 { std::fs::write(p, format!("{}\n", self.1).repeat(n)) } else { std::fs::remove_file(p) };
        if let Err(e) = r.or_else(|e| if e.kind() == std::io::ErrorKind::NotFound && n == 0 { Ok(()) } else { Err(e) }) {
            eprintln!("{}: {e}", p.display())
        }
    }
    /// Mods only counts lines: those of another Luma go when the controller starts.
    pub fn forget_old(dir: &Path, version: &str) {
        for p in std::fs::read_dir(dir).into_iter().flatten().flatten().map(|e| e.path()) {
            let is = p.file_name().and_then(|n| n.to_str()).is_some_and(|n| n.contains(".failed-"));
            if is && !std::fs::read_to_string(&p).unwrap_or_default().lines().any(|l| l == format!("version {version}")) {
                let _ = std::fs::remove_file(p);
            }
        }
    }
}
pub fn version(os_release: &str) -> String {
    let v = os_release.lines().find_map(|l| l.strip_prefix("OSTREE_VERSION=")).unwrap_or("").trim_matches(['"', '\'']);
    if v.is_empty() { "unknown" } else { v }.into()
}

/// How a sign-in goes on, for the count its program keeps: a desktop that falls again and again must not bring the login screen for ever.
pub struct Went {
    since: Instant,
    said: bool,
    lost: u32,
    falls: u32,
}
const MINUTE: u64 = 60;
impl Went {
    pub fn new(now: Instant) -> Went {
        Went { since: now, said: false, lost: 0, falls: 0 }
    }
    /// The desktop fell; `lost`: the hold did, and the apps with it. True when that is enough: the fourth time in a row that it wasn't there for a whole minute.
    pub fn fell(&mut self, now: Instant, lost: bool) -> bool {
        if now.duration_since(self.since).as_secs() >= MINUTE {
            self.falls = 0
        }
        self.since = now;
        self.lost += lost as u32;
        self.falls += 1;
        self.falls > 3
    }
    /// It is there again. How long that took says nothing about how it goes: only from here on its time counts.
    pub fn again(&mut self, now: Instant) {
        self.since = now
    }
    pub fn was_well(&self) -> bool {
        self.said
    }
    /// True once, a minute after the last fall.
    pub fn well(&mut self, now: Instant) -> bool {
        let w = !self.said && now.duration_since(self.since).as_secs() >= MINUTE;
        self.said |= w;
        w
    }
    pub fn over(&self, fault: bool) -> &'static str {
        if fault || self.lost > 1 {
            "over fault"
        } else {
            "over"
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Read;
    use std::os::unix::net::UnixListener;
    use std::path::PathBuf;
    fn ms(n: u64) -> Duration {
        Duration::from_millis(n)
    }
    fn place(name: &str) -> PathBuf {
        let p = std::env::temp_dir().join(format!("luma-in-{name}-{}", std::process::id()));
        let _ = std::fs::remove_file(&p);
        p
    }
    fn run(p: &Path, wait: u64) -> (String, Duration) {
        let (mut o, t) = (vec![], Instant::now());
        login(p, "kde minute", ms(wait), &mut o);
        (String::from_utf8(o).unwrap(), t.elapsed())
    }
    /// The next one that asks, and what it asks.
    fn next(l: &UnixListener) -> (BufReader<UnixStream>, String) {
        let mut r = BufReader::new(l.accept().unwrap().0);
        let q = line(&mut r, None);
        (r, q)
    }
    #[test]
    fn a_controller_that_only_just_starts_is_waited_for() {
        let p = place("late");
        let q = p.clone();
        let c = std::thread::spawn(move || {
            std::thread::sleep(ms(400));
            let (mut r, q) = next(&UnixListener::bind(q).unwrap());
            r.get_mut().write_all(b"here\nok\nwell\nover fault\n").unwrap();
            q
        });
        assert_eq!(run(&p, 5000).0, "ok\nwell\nover fault\n");
        assert_eq!(c.join().unwrap(), "login kde minute");
        let _ = std::fs::remove_file(&p);
        let (o, t) = run(&p, 5000);
        assert!(o == "error no answer\n" && t < ms(2500), "{o} {t:?}");
    }
    #[test]
    fn a_desktop_that_never_comes_has_an_end() {
        let p = place("never");
        let l = UnixListener::bind(&p).unwrap();
        let c = std::thread::spawn(move || {
            let (mut r, _) = next(&l);
            r.get_mut().write_all(b"here\n").unwrap();
            // hears that nobody waits any more, and takes its time to clean up
            assert_eq!(r.read(&mut [0; 9]).unwrap(), 0);
            std::thread::sleep(ms(300));
            r.get_mut().write_all(b"error the sign-in didn't wait\n").unwrap();
        });
        let (o, t) = run(&p, 300);
        assert!(o == "error it took too long\n" && t >= ms(600) && t < ms(4000), "{o} {t:?}");
        c.join().unwrap();
        let _ = std::fs::remove_file(&p);
    }
    #[test]
    fn a_controller_that_is_started_anew_goes_on() {
        let p = place("anew");
        let l = UnixListener::bind(&p).unwrap();
        let c = std::thread::spawn(move || {
            let (mut r, _) = next(&l);
            r.get_mut().write_all(b"here\nok\n").unwrap();
            drop(r);
            let (mut r, q) = next(&l);
            r.get_mut().write_all(b"ok\nover\n").unwrap();
            let (mut r, _) = next(&l);
            r.get_mut().write_all(b"here\nok\n").unwrap();
            drop(r);
            let (mut r, _) = next(&l);
            r.get_mut().write_all(b"error the desktop is gone\n").unwrap();
            q
        });
        assert_eq!(run(&p, 5000).0, "ok\nover\n");
        assert_eq!(run(&p, 5000).0, "ok\nover fault\n");
        assert_eq!(c.join().unwrap(), "login kde minute resume");
        let _ = std::fs::remove_file(&p);
    }
    #[test]
    fn a_minute_counts_from_the_last_fall() {
        let t = Instant::now();
        let s = |n| t + Duration::from_secs(n);
        let mut w = Went::new(t);
        assert!(!w.well(s(59)));
        assert!(!w.fell(s(59), false));
        assert!(!w.well(s(118)) && w.well(s(119)) && !w.well(s(500)));
        assert_eq!((w.over(false), w.over(true)), ("over", "over fault"));
        assert!(!w.fell(s(600), true));
        assert_eq!(w.over(false), "over");
        assert!(!w.fell(s(900), true));
        assert_eq!(w.over(false), "over fault");
    }
    #[test]
    fn four_falls_without_a_minute_are_enough_however_long_it_takes_to_come_back() {
        let t = Instant::now();
        let s = |n| t + Duration::from_secs(n);
        let mut w = Went::new(t);
        // 90 s for each start, then 5 s of life
        assert!(!w.fell(s(5), false));
        for n in 1..3 {
            w.again(s(95 * n));
            assert!(!w.fell(s(95 * n + 5), false));
        }
        w.again(s(285));
        assert!(w.fell(s(290), false));
        // a whole minute starts the count again; a hold that is lost is in the same one
        let mut w = Went::new(t);
        for n in [5, 10, 15] {
            assert!(!w.fell(s(n), n == 10));
            w.again(s(n))
        }
        assert!(!w.fell(s(75), false));
        for n in [80, 85] {
            assert!(!w.fell(s(n), true))
        }
        assert!(w.fell(s(90), true));
    }
    #[test]
    fn a_desktop_that_failed_twice_is_left_out_by_itself() {
        let d = place("failed");
        std::fs::create_dir(&d).unwrap();
        let of = |n: &str, v: &str| Failed::of(&d, 1000, n, v);
        of("kde", "1").set(of("kde", "1").count() + 1);
        assert_eq!((of("kde", "1").count(), of("gnome", "1").count(), Failed::of(&d, 1001, "kde", "1").count()), (1, 0, 0));
        of("kde", "1").set(of("kde", "1").count() + 1);
        assert_eq!((of("kde", "1").count(), of("kde", "2").count()), (SKIP, 0));
        of("gnome", "2").set(1);
        Failed::forget_old(&d, "2");
        assert_eq!((of("kde", "1").count(), of("gnome", "2").count()), (0, 1));
        of("gnome", "2").set(0);
        of("gnome", "2").set(0);
        for n in ["prairie", "", "../kde", "a b"] {
            of(n, "2").set(5);
            assert_eq!(of(n, "2").count(), 0)
        }
        assert_eq!(std::fs::read_dir(&d).unwrap().count(), 0);
        std::fs::remove_dir(&d).unwrap();
        assert_eq!((version("A=1\nOSTREE_VERSION='20270102.1'\n").as_str(), version("").as_str()), ("20270102.1", "unknown"));
    }
    #[test]
    fn it_waits_longer_for_another_desktop() {
        assert!(patience("prairie") == Duration::from_secs(60) && patience("kde") == Duration::from_secs(90) && LAST < patience("prairie"));
    }
}
