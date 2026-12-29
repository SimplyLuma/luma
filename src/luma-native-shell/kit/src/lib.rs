//! What every native piece of Luma's shell shares. A piece is one small program: it draws its own
//! pixels in memory, talks to the shell over the pipe the shell started it with, and to Mutter
//! through layer-shell. It sleeps until one of the two has something to say.
pub mod icon;
pub mod link;
pub mod look;
pub mod motion;
pub mod paint;
pub mod text;
#[cfg(target_os = "linux")]
pub mod wl;
