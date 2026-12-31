//! `swapd login NAME [instead]`: what pkg/luma-hold-session runs for the length of a sign-in, and what the controller tells it. A line each:
//! "ok" the desktop is there | "error WHY" it isn't, and what was begun is taken back | "well" a minute went by without a fall | "over" the person signed out |
//! "over fault" the desktop fell again and again, or the apps were lost with the hold twice. "instead": NAME is the way back, not what the person chose.
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::path::Path;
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

/// How a sign-in goes on, for the count its program keeps: a desktop that falls again and again must not bring the login screen for ever.
pub struct Went {
    since: Instant,
    said: bool,
    lost: u32,
}
impl Went {
    pub fn new(now: Instant) -> Went {
        Went { since: now, said: false, lost: 0 }
    }
    /// The desktop fell; `lost`: the hold did, and the apps with it.
    pub fn fell(&mut self, now: Instant, lost: bool) {
        self.since = now;
        self.lost += lost as u32
    }
    /// True once, a minute after the last fall.
    pub fn well(&mut self, now: Instant) -> bool {
        let w = !self.said && now.duration_since(self.since).as_secs() >= 60;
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
        w.fell(s(59), false);
        assert!(!w.well(s(118)) && w.well(s(119)) && !w.well(s(500)));
        assert_eq!((w.over(false), w.over(true)), ("over", "over fault"));
        w.fell(s(600), true);
        assert_eq!(w.over(false), "over");
        w.fell(s(900), true);
        assert_eq!(w.over(false), "over fault");
    }
    #[test]
    fn it_waits_longer_for_another_desktop() {
        assert!(patience("prairie") == Duration::from_secs(60) && patience("kde") == Duration::from_secs(90) && LAST < patience("prairie"));
    }
}
