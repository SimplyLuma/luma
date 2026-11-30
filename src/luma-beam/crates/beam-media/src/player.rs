//! Media mode player: the receiver plays a URL itself (playbin3) and the
//! sender drives it as a remote (OSP remote playback).

use std::sync::{Arc, Mutex};

use gst::prelude::*;
use tokio::sync::mpsc;

use crate::{make, Error, Result};

#[derive(Clone, Debug)]
pub enum PlayerSink {
    /// Fullscreen window in a session, kmssink on a bare console; default audio.
    Auto,
    /// Discard audio and video at the playback rate (tests, headless).
    Fake,
}

#[derive(Clone, Debug, PartialEq)]
pub enum PlayerEvent {
    /// Something in the snapshot changed (state, duration, buffering).
    Changed,
    Ended,
    Error(String),
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Snapshot {
    pub position: Option<f64>,
    pub duration: Option<f64>,
    pub paused: bool,
    pub stalled: bool,
    pub ended: bool,
    pub volume: f64,
    pub muted: bool,
    pub rate: f64,
    /// Media loaded far enough to report a duration or play.
    pub loaded: bool,
}

#[derive(Default)]
struct Shared {
    want_paused: bool,
    buffering: bool,
    ended: bool,
    playing: bool,
    rate: f64,
}

pub struct Player {
    playbin: gst::Element,
    shared: Arc<Mutex<Shared>>,
    pub events: mpsc::UnboundedReceiver<PlayerEvent>,
    uri: String,
}

impl Player {
    pub fn new(uri: &str, sink: PlayerSink) -> Result<Self> {
        let playbin = make("playbin3").or_else(|_| make("playbin"))?;
        playbin.set_property("uri", uri);
        match sink {
            PlayerSink::Fake => {
                let v = make("fakevideosink")?;
                let a = make("fakesink")?;
                a.set_property("sync", true);
                playbin.set_property("video-sink", &v);
                playbin.set_property("audio-sink", &a);
            }
            PlayerSink::Auto => {
                let (v, _) = crate::video_recv::auto_sink()?;
                playbin.set_property("video-sink", &v);
            }
        }
        let shared = Arc::new(Mutex::new(Shared { rate: 1.0, ..Default::default() }));
        let (tx, rx) = mpsc::unbounded_channel();
        let bus = playbin.bus().expect("playbin has a bus");
        let (sh, pb) = (shared.clone(), playbin.downgrade());
        std::thread::Builder::new()
            .name("beam-player-bus".into())
            .spawn(move || loop {
                let Some(msg) = bus.timed_pop(gst::ClockTime::from_mseconds(250)) else {
                    if tx.is_closed() || pb.upgrade().is_none() {
                        break;
                    }
                    continue;
                };
                let ev = match msg.view() {
                    gst::MessageView::Error(e) => {
                        let text = format!("{} ({})", e.error(), e.debug().unwrap_or_default());
                        Some(PlayerEvent::Error(text))
                    }
                    gst::MessageView::Eos(_) => {
                        sh.lock().unwrap().ended = true;
                        Some(PlayerEvent::Ended)
                    }
                    gst::MessageView::Buffering(b) => {
                        let pct = b.percent();
                        let (resume, changed) = {
                            let mut s = sh.lock().unwrap();
                            let was = s.buffering;
                            s.buffering = pct < 100;
                            (was && !s.buffering && !s.want_paused, was != s.buffering)
                        };
                        if let Some(p) = pb.upgrade() {
                            if pct < 100 && changed {
                                let _ = p.set_state(gst::State::Paused);
                            } else if resume {
                                let _ = p.set_state(gst::State::Playing);
                            }
                        }
                        changed.then_some(PlayerEvent::Changed)
                    }
                    gst::MessageView::StateChanged(s) if msg.src().map(|o| o.type_().is_a(gst::Pipeline::static_type())).unwrap_or(false) => {
                        sh.lock().unwrap().playing = s.current() == gst::State::Playing;
                        Some(PlayerEvent::Changed)
                    }
                    gst::MessageView::DurationChanged(_) | gst::MessageView::AsyncDone(_) => Some(PlayerEvent::Changed),
                    _ => None,
                };
                if let Some(ev) = ev {
                    let fatal = matches!(ev, PlayerEvent::Error(_));
                    if tx.send(ev).is_err() || fatal {
                        break;
                    }
                }
            })
            .expect("spawn player bus thread");
        Ok(Self { playbin, shared, events: rx, uri: uri.to_string() })
    }

    pub fn uri(&self) -> &str {
        &self.uri
    }

    pub fn play(&self) -> Result<()> {
        let mut s = self.shared.lock().unwrap();
        s.want_paused = false;
        if s.ended {
            // Play after the end starts over, as a media element does.
            s.ended = false;
            drop(s);
            self.seek(0.0)?;
        } else if s.buffering {
            return Ok(());
        } else {
            drop(s);
        }
        self.playbin.set_state(gst::State::Playing)?;
        Ok(())
    }

    pub fn pause(&self) -> Result<()> {
        self.shared.lock().unwrap().want_paused = true;
        self.playbin.set_state(gst::State::Paused)?;
        Ok(())
    }

    pub fn seek(&self, seconds: f64) -> Result<()> {
        let rate = self.shared.lock().unwrap().rate;
        self.seek_rate(seconds.max(0.0), rate)
    }

    fn seek_rate(&self, seconds: f64, rate: f64) -> Result<()> {
        let pos = gst::ClockTime::from_nseconds((seconds * 1e9) as u64);
        self.shared.lock().unwrap().ended = false;
        self.playbin
            .seek(
                rate,
                gst::SeekFlags::FLUSH | gst::SeekFlags::ACCURATE,
                gst::SeekType::Set,
                pos,
                gst::SeekType::None,
                gst::ClockTime::NONE,
            )
            .map_err(|e| Error::Gst(e.to_string()))
    }

    pub fn set_rate(&self, rate: f64) -> Result<()> {
        if !(0.0625..=16.0).contains(&rate) {
            return Err(Error::Gst(format!("playback rate {rate} out of range")));
        }
        let pos = self.position().unwrap_or(0.0);
        self.shared.lock().unwrap().rate = rate;
        self.seek_rate(pos, rate)
    }

    pub fn set_volume(&self, v: f64) {
        self.playbin.set_property("volume", v.clamp(0.0, 1.0));
    }

    pub fn set_muted(&self, m: bool) {
        self.playbin.set_property("mute", m);
    }

    fn position(&self) -> Option<f64> {
        self.playbin.query_position::<gst::ClockTime>().map(|t| t.nseconds() as f64 / 1e9)
    }

    pub fn snapshot(&self) -> Snapshot {
        let s = self.shared.lock().unwrap();
        let duration = self.playbin.query_duration::<gst::ClockTime>().map(|t| t.nseconds() as f64 / 1e9);
        Snapshot {
            position: self.position(),
            duration,
            paused: s.want_paused || !s.playing,
            stalled: s.buffering,
            ended: s.ended,
            volume: self.playbin.property::<f64>("volume"),
            muted: self.playbin.property::<bool>("mute"),
            rate: s.rate,
            loaded: duration.is_some() || s.playing,
        }
    }
}

impl Drop for Player {
    fn drop(&mut self) {
        let _ = self.playbin.set_state(gst::State::Null);
    }
}
