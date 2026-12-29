//! Luma's Dock as a program of its own. The shell starts it, says what is on it and where it
//! stands (link.rs has the wire, README.md the words), and does what it is asked: open, pin, menu.
#![cfg_attr(not(target_os = "linux"), allow(dead_code))]
mod model;
mod view;
#[cfg(target_os = "linux")]
mod run;

fn main() {
    if std::env::args().nth(1).as_deref() == Some("--render-tiles") {
        return luma_piece::icon::render_main();
    }
    #[cfg(target_os = "linux")]
    run::run();
}
