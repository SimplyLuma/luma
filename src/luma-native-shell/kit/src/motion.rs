//! Motion: one eased way from here to there, a spring for things a finger lets go of, and the
//! rule for a flick. Times in milliseconds of the monotonic clock.

pub fn now_ms() -> f64 {
    // The pieces measure and time in the clock Wayland's events use.
    let mut t = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut t) };
    t.tv_sec as f64 * 1e3 + t.tv_nsec as f64 / 1e6
}

pub fn ease_out_quad(t: f32) -> f32 {
    let t = t.clamp(0., 1.);
    t * (2. - t)
}

/// A value on its way. Asked for a new goal in the middle, it goes on from where it is.
#[derive(Clone, Copy, Debug)]
pub struct Tween {
    from: f32,
    pub to: f32,
    start: f64,
    time: f32,
}

impl Tween {
    pub fn at(value: f32) -> Tween {
        Tween { from: value, to: value, start: 0., time: 0. }
    }
    pub fn go(&mut self, to: f32, time: f32, now: f64) {
        if to != self.to {
            *self = Tween { from: self.get(now), to, start: now, time };
        }
    }
    pub fn get(&self, now: f64) -> f32 {
        if self.done(now) {
            return self.to;
        }
        self.from + (self.to - self.from) * ease_out_quad((now - self.start) as f32 / self.time)
    }
    pub fn done(&self, now: f64) -> bool {
        self.time <= 0. || now - self.start >= self.time as f64
    }
}

/// How far something let go at `speed` (pixels a millisecond) still runs, and its place `ms` later:
/// the friction of a finger's scroll, the same everywhere in the shell.
pub fn glide(speed: f32, ms: f32) -> f32 {
    const FRICTION: f32 = 0.004;
    speed / FRICTION * (1. - (-FRICTION * ms).exp())
}

/// A flick counts when the finger was still moving as it left: fast enough, the way it had come.
pub fn is_flick(moved: f32, speed: f32) -> bool {
    speed.abs() > 0.5 && moved * speed > 0.
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_new_goal_starts_where_the_old_one_was() {
        let mut t = Tween::at(0.);
        t.go(10., 100., 0.);
        let half = t.get(50.);
        assert!(half > 5. && half < 10.);
        t.go(0., 100., 50.);
        assert_eq!(t.get(50.), half);
        assert_eq!(t.get(150.), 0.);
        assert!(t.done(150.));
    }
}
