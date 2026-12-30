//! Who gives an app its keys while the desktops change, so that none is lost and none comes twice, however late anybody is.
//!
//! Three see every key: the kernel; the controller, which reads the keyboards from before the click until it is told to stop and passes everything
//! on in the kernel's order ("the stream"); and the desktops, which deliver what they read, in the same order, as soon as they can. The kernel's time
//! together with the key and its direction says that two reports are the same key. The process of the app in use is the only place where they come
//! together, and it alone decides. No clock decides and no message has to arrive in time.
//!
//! ```text
//! DESKTOP   the desktop's keys go to the app and are remembered (`told`).
//!   | keys-begin: every process has said yes before the controller takes the screen away from the desktop
//! TAPS      the same, but a letter goes down and up at once: its release may be late or never come, and the app would repeat it by itself.
//!   | swap: each process says what it was told and listens to the old desktop no longer; that answer is final
//! STREAM    `mark` = the last key the old desktop had delivered, to anybody. What the stream has up to there it had; everything later is given from
//!   |       the stream and remembered (`seen`). The new desktop's keys wait (`desk`) in whichever process they arrive.
//!   | the new desktop has given the keyboard to this window, stays with that, and delivers it a key that is in `seen`: so it reads the keyboard, and whatever comes after that key comes from it
//! DESKTOP   what waits in `desk` and what comes is given unless it is in `seen`. What the stream still brings is nobody's: the desktop has it too.
//! ```
//! It also ends without that proof: the desktop wants the keyboard elsewhere, the screen is locked, or nothing was typed for eight seconds. Then the
//! same rule holds within the app, and every other process gives what waited there if it is later than the last key in `seen`.
//!
//! What is typed into something of the desktop's own (a menu, a search, a password prompt, a lock) is for nobody else. The desktop tells no app that it
//! has such a thing, only that the keyboard is gone, and a desktop that is waking up takes it away for a moment, too. So a lost letter is the lesser evil:
//! - the keyboard has stayed with the window for a second, or a hand was at the mouse since: taking it away is meant, the stream ends with it;
//! - otherwise the keys wait, for four seconds at most. The app gets them when it gets the keyboard back, but only letters: with Enter, Escape, Tab, a
//!   shortcut or a click among them they may have been what closed a prompt, and then none of them goes anywhere;
//! - a second after the change the person sees the new desktop: if it has not given the keyboard to the window by then, the keys wait in the same way;
//! - when the desktop BEFORE had the keyboard for itself, no app gets the stream at all (main.rs: `to_feed`).
use std::collections::VecDeque;
use std::time::Instant;

/// The kernel's time in milliseconds, the key, down (1), up (0) or still down (2, only in the stream).
pub type Ev = (u32, u32, u32);
/// A text an input method of the desktop made of a key it kept for itself, in the list of what the app was told.
pub const TEXT: u32 = u32::MAX;
/// From this number on it is no key but a button of the mouse or a finger on the screen: a hand that may open or close something.
pub const HAND: u32 = 256;
/// A desktop that is just waking up may give the keyboard here and there; so long it has to stay with it.
pub const CALM: u128 = 1000;
/// How long a key is remembered.
pub const KEYS: u32 = 10_000;

pub fn modifier(k: u32) -> u32 {
    match k {
        42 | 54 => 1,
        29 | 97 => 4,
        56 => 8,
        100 => 128,
        125 | 126 => 64,
        _ => 0,
    }
}
/// Is `a` later than `b` on a clock that starts again after 49 days?
pub fn later(a: u32, b: u32) -> bool {
    a.wrapping_sub(b) as i32 > 0
}
/// Two readers may round the kernel's time differently. Both keep the order, so the first that fits is the one.
pub fn find(l: &VecDeque<Ev>, x: Ev) -> Option<usize> {
    l.iter().position(|y| y.1 == x.1 && y.2 == x.2 && (y.0.wrapping_sub(x.0) as i32).unsigned_abs() <= 3)
}
pub fn note(l: &mut VecDeque<Ev>, x: Ev) {
    l.push_back(x);
    if l.len() > 1024 {
        l.pop_front();
    }
}
/// What was typed is remembered no longer than it can come twice.
pub fn forget(l: &mut VecDeque<Ev>, now: u32) {
    l.retain(|k| now.wrapping_sub(k.0) < KEYS || k.0.wrapping_sub(now) < 1000)
}
/// The last key the desktop has delivered, and how many texts of an input method came after it.
pub fn last(l: &VecDeque<Ev>) -> (Option<u32>, u32) {
    let n = l.iter().rev().take_while(|k| k.1 == TEXT).count();
    (l.iter().rev().nth(n).map(|k| k.0), n as u32)
}
/// Keys that a desktop takes for itself, by what is held down with them: after one of these the keyboard may be somewhere else.
fn for_desktop(k: u32, mods: u32) -> bool {
    let (ctrl, alt, logo) = (mods & 4 != 0, mods & 8 != 0, mods & 64 != 0);
    let own = matches!(k, 99 | 116 | 142 | 152 | 205); // print, power, sleep, lock
    let moves = matches!(k, 1 | 15 | 28 | 41 | 57 | 59..=68 | 87 | 88); // escape, tab, enter, the key above tab, space, F1 to F12
    own || logo || modifier(k) == 64 || (alt && (ctrl && modifier(k) == 0 || moves))
}
/// Keys that may close a menu or a prompt, or say yes to it; and those a shortcut begins with.
fn closes(k: u32) -> bool {
    matches!(k, 1 | 15 | 28 | 96) || modifier(k) & (4 | 8 | 64) != 0
}
/// Keys that wait for the next one to become a letter, and for how many: by the layout the app was given.
pub fn waiting(keymap: &str) -> Vec<(u32, u8)> {
    let code = |n: &str| {
        let l = keymap.lines().find(|l| l.trim_start().strip_prefix(n).map(|r| r.trim_start().starts_with('=')).unwrap_or(false))?;
        l.split('=').nth(1)?.trim().trim_end_matches(';').trim().parse::<u32>().ok()?.checked_sub(8)
    };
    let mut v = vec![];
    for p in keymap.split("key <").skip(1) {
        let Some((n, r)) = p.split_once('>') else { continue };
        let r = r.split("};").next().unwrap_or("");
        let many = if r.contains("Multi_key") { 2 } else { r.contains("dead_") as u8 };
        if let Some(c) = (many > 0).then(|| code(&format!("<{n}>"))).flatten() {
            v.push((c, many))
        }
    }
    v
}

#[derive(Debug, PartialEq, Clone, Copy)]
pub enum Give {
    Key(Ev),
    Mods(u32, (u32, u32)),
}
/// The app in use, from the swap until the new desktop has shown that it reads the keyboard.
#[derive(Default)]
pub struct Feed {
    pub mark: u32,
    pub had: VecDeque<Ev>, // what the desktop before delivered in the very millisecond of `mark`
    pub texts: u32,        // so many presses after it an input method had already made text of
    pub start: u32,
    pub mods: u32,      // what is held down with the letters, by the stream
    pub said: u32,      // and what the app was last told about it
    pub down: Vec<u32>, // held down as far as the app knows: never a letter
    pub held: Vec<u32>, // held down as far as the new desktop knows
    pub seen: VecDeque<Ev>,
    pub count: u32,
    pub repeat: (u32, u32), // times a second, and after how long
    pub waiting: Vec<(u32, u8)>,
    pub up: Vec<u32>,                  // of the keys from before the change, those that had come up
    pub waits: u8,                     // so many keys until the letter that was begun is whole
    pub long: Option<(u32, u32, u32)>, // the letter pressed last, still down: which, since when, how often the app has repeated it
    /// The desktop has taken the keyboard away again, since when. For a second that may be its own disorder and the keys wait; then they are nobody's.
    pub taken: Option<Instant>,
    pub kept: Vec<Ev>,         // what came since then
    pub calm: Option<Instant>, // since when it has been so
    pub hand: bool,            // the mouse was used in the new desktop
    pub agreed: bool,          // the desktop has given the keyboard to the same window: when it takes it away now, that counts
}
impl Feed {
    pub fn new(mark: u32, texts: u32, told: &VecDeque<Ev>, down: Vec<u32>, now: u32) -> Feed {
        let mods = down.iter().fold(0, |m, k| m | modifier(*k));
        let had = told.iter().filter(|k| k.0 == mark && k.1 != TEXT).copied().collect();
        Feed { mark, had, texts, start: now, mods, said: mods, down, repeat: (25, 600), ..Default::default() }
    }
    /// How often a key held down since `a` is repeated until `b`.
    fn times(&self, a: u32, b: u32) -> u32 {
        let (rate, delay) = self.repeat;
        match b.wrapping_sub(a).checked_sub(delay) {
            Some(x) if later(b, a) && rate > 0 => 1 + x.min(60_000) * rate / 1000,
            _ => 0,
        }
    }
    /// A key of the stream. None: the desktop takes this one, and then the keyboard may be anywhere (a lock, a menu, another window).
    pub fn stream(&mut self, x: Ev, locks: &mut (u32, u32), out: &mut Vec<Give>) -> Option<()> {
        let (t, k, v) = x;
        if v == 2 {
            // still down: as often as the app itself would have repeated it
            if let Some((q, since, n)) = self.long.filter(|l| l.0 == k && self.taken.is_none()) {
                let due = self.times(since, t);
                if due > n {
                    self.long = Some((q, since, n + 1));
                    out.extend([Give::Key((t, k, 1)), Give::Key((t, k, 0))])
                }
            }
            return Some(());
        }
        let bit = modifier(k);
        let mods = if v == 1 { self.mods | bit } else { self.mods & !bit };
        let mut old = if t == self.mark { find(&self.had, x).map(|p| self.had.remove(p)).is_some() } else { !later(t, self.mark) };
        if !old && v == 1 && bit == 0 && self.texts > 0 {
            self.texts -= 1;
            old = true
        }
        if !old && v == 1 && for_desktop(k, mods) {
            if later(t, self.start) {
                return None;
            }
            old = true // from before the change
        }
        if self.taken.is_some() {
            if v == 1 && closes(k) {
                return None;
            }
            self.kept.push(x);
            return (self.kept.len() < 256).then_some(());
        }
        self.mods = mods;
        note(&mut self.seen, x);
        // what is held down at the start is so by the last word of the desktop before; what the stream tells of earlier times is history
        if old {
            self.up.retain(|q| *q != k);
            if v == 0 {
                self.up.push(k)
            }
        } else if !self.up.is_empty() {
            for q in std::mem::take(&mut self.up) {
                if let Some(p) = self.down.iter().position(|d| *d == q) {
                    self.down.remove(p);
                    out.push(Give::Key((t, q, 0)))
                }
            }
        }
        if bit == 0 && !matches!(k, 58 | 69) {
            if v == 1 {
                self.long = Some((k, t, if old { self.times(t, self.start) } else { 0 }))
            } else if self.long.map(|l| l.0 == k).unwrap_or(false) {
                self.long = None
            }
        }
        if v == 0 {
            // a letter came up as soon as it went down
            if old {
                return Some(());
            }
            if let Some(p) = self.down.iter().position(|q| *q == k) {
                self.down.remove(p);
                out.push(Give::Key(x));
                self.tell(*locks, out)
            }
            return Some(());
        }
        if old || mods & 64 != 0 {
            return Some(());
        } // with the logo key it is the desktop's
        self.count += 1;
        if bit != 0 {
            self.down.push(k);
            out.push(Give::Key(x));
            self.tell(*locks, out);
            return Some(());
        }
        self.tell(*locks, out);
        out.extend([Give::Key(x), Give::Key((t, k, 0))]);
        match k {
            58 => locks.0 ^= 2,
            69 => locks.0 ^= 16,
            _ => {
                self.waits = self.waits.saturating_sub(1).max(self.waiting.iter().find(|w| w.0 == k).map(|w| w.1).unwrap_or(0));
                return Some(());
            }
        }
        out.push(Give::Mods(self.mods, *locks));
        Some(())
    }
    fn tell(&mut self, locks: (u32, u32), out: &mut Vec<Give>) {
        if self.said != self.mods {
            self.said = self.mods;
            out.push(Give::Mods(self.mods, locks))
        }
    }
    pub fn agree(&mut self) {
        self.agreed = true;
        self.calm = Some(Instant::now())
    }
    /// The desktop takes the keyboard away. False: that is meant, and the stream ends; true: it may be its own disorder, and the keys wait.
    pub fn take(&mut self) -> bool {
        if self.taken.is_none() && (self.hand || self.agreed && self.calm()) {
            return false;
        }
        self.taken.get_or_insert_with(Instant::now);
        true
    }
    /// A hand at the mouse, in the new desktop. False: nobody knows what it has opened or closed. A finger on a touchpad may only be resting there.
    pub fn hand(&mut self, k: u32) -> bool {
        self.hand = true;
        self.taken.is_none() && (self.agreed || k == 330)
    }
    fn calm(&self) -> bool {
        self.calm.map(|t| t.elapsed().as_millis() > CALM).unwrap_or(false)
    }
    /// The desktop has given the keyboard to the same window: what waited is the app's after all.
    pub fn back(&mut self) -> Vec<Ev> {
        self.agree();
        self.taken = None;
        std::mem::take(&mut self.kept)
    }
    /// May the desktop have it from here on? It has left the keyboard where it is for a while, and has delivered a key that is in `seen`; it knows of everything the app believes to be held down, or
    /// nobody would say when that comes up; no letter is half written, for the desktop may write the next one through an input method that has not
    /// seen the first half; and none is being repeated.
    pub fn proven<'a>(&self, mut desk: impl Iterator<Item = &'a Ev>) -> bool {
        self.agreed
            && self.taken.is_none()
            && self.calm()
            && self.waits == 0
            && self.long.map(|l| l.2 == 0).unwrap_or(true)
            && self.down.iter().all(|k| self.held.contains(k))
            && desk.any(|x| find(&self.seen, *x).is_some())
    }
    pub fn end(&self) -> u32 {
        self.seen.iter().map(|k| k.0).fold(self.mark, |a, b| if later(b, a) { b } else { a })
    }
}
/// After the stream: has the app had this key of the desktop's already?
pub fn had(seen: &mut VecDeque<Ev>, x: Ev) -> bool {
    match find(seen, x) {
        Some(p) => {
            seen.drain(..=p); // in order: what was before it does not come any more
            true
        }
        None => {
            if seen.back().map(|l| later(x.0, l.0)).unwrap_or(false) {
                seen.clear()
            }
            false
        }
    }
}
