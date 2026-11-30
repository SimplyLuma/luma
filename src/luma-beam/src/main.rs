//! luma-beam: Beam sender, receiver and measurement tool.

use std::net::SocketAddr;
use std::time::Duration;

use anyhow::{anyhow, bail, Context};
use beam_media::audio::AudioSource;
use beam_media::codecs::{self, Codec};
use beam_media::portal::CaptureKind;
use beam_media::video_recv::Sink;
use beam_proto::{input_class, Input, Mode, Resolution};
use beam_transport::quic;
use luma_beam::session::media::{self, MediaCommand};
use luma_beam::session::receiver::{self, ReceiverOptions};
use luma_beam::session::sender::{self, Carriage, InputSink, SenderOptions, SourceSpec};

const USAGE: &str = "usage:
  luma-beam probe
  luma-beam receive [--listen ADDR:PORT] [--sink auto|fake|ELEMENT] [--marks] [--decoder NAME] [--sw-only|--hw-only]
                    [--codecs hevc,h264] [--audio-sink none|ELEMENT] [--native WxH] [--input-test] [--no-media] [--once] [-q]
  luma-beam send --to ADDR:PORT [--pin FINGERPRINT] [SENDER OPTIONS]
  luma-beam send --to ADDR:PORT [--pin FINGERPRINT] --media URL [--mime TYPE] [--paused] [--start SECONDS]
      media mode: the receiver plays URL; stdin lines play|pause|seek S|volume V|mute|unmute|rate R|stop,
      one STATE line per receiver state on stdout
  luma-beam bench [SENDER OPTIONS] [--sink ...] [--decoder NAME]
sender options:
  --source test|monitor|window|virtual|monitor:CONNECTOR|window:ID  --mode mirror|extend|window|stage  --codecs hevc,h264
  --encoder NAME  --sw-only|--hw-only  --size WxH  --fps N  --bitrate N[k|M]  --fixed-bitrate
  --audio test|system|none  --duration SECONDS  --carriage streams|datagrams  --max-inflight N  --deadline-ms N  --allow-input  -q
  with --allow-input, stdin lines 'input off' / 'input on' withdraw and restore the grant
";

struct Args(Vec<String>);

impl Args {
    fn flag(&mut self, name: &str) -> bool {
        if let Some(i) = self.0.iter().position(|a| a == name) {
            self.0.remove(i);
            true
        } else {
            false
        }
    }
    fn value(&mut self, name: &str) -> anyhow::Result<Option<String>> {
        match self.0.iter().position(|a| a == name) {
            Some(i) if i + 1 < self.0.len() => {
                let v = self.0.remove(i + 1);
                self.0.remove(i);
                Ok(Some(v))
            }
            Some(_) => bail!("{name} needs a value"),
            None => Ok(None),
        }
    }
    fn done(&self) -> anyhow::Result<()> {
        if let Some(a) = self.0.first() {
            bail!("unknown argument {a}\n{USAGE}");
        }
        Ok(())
    }
}

fn parse_rate(s: &str) -> anyhow::Result<u32> {
    let (num, mul) = match s.chars().last() {
        Some('k' | 'K') => (&s[..s.len() - 1], 1_000.0),
        Some('M' | 'm') => (&s[..s.len() - 1], 1_000_000.0),
        _ => (s, 1.0),
    };
    Ok((num.parse::<f64>().context("bitrate")? * mul) as u32)
}

fn parse_size(s: &str) -> anyhow::Result<(u32, u32)> {
    let (w, h) = s.split_once('x').ok_or_else(|| anyhow!("size is WxH"))?;
    Ok((w.parse()?, h.parse()?))
}

fn parse_codecs(s: &str) -> anyhow::Result<Vec<Codec>> {
    s.split(',').map(|c| Codec::parse(c).ok_or_else(|| anyhow!("unknown codec {c}"))).collect()
}

fn hw_sw(a: &mut Args) -> (bool, bool) {
    let sw_only = a.flag("--sw-only");
    let hw_only = a.flag("--hw-only");
    (!sw_only, !hw_only)
}

struct LogInput(u64);

impl InputSink for LogInput {
    fn input(&mut self, input: &Input) {
        self.0 += 1;
        if self.0 % 60 == 1 {
            eprintln!("send: input back-channel: {input:?} ({} so far)", self.0);
        }
    }
}

fn sender_options(a: &mut Args) -> anyhow::Result<(SenderOptions, f64)> {
    let source = a.value("--source")?.unwrap_or_else(|| "test".into());
    let mode = match a.value("--mode")?.as_deref().unwrap_or("mirror") {
        "mirror" => Mode::Mirror,
        "extend" => Mode::Extend,
        "window" => Mode::Window,
        "stage" => Mode::Stage,
        m => bail!("unknown mode {m}"),
    };
    let src = match source.as_str() {
        "test" => SourceSpec::Test { marks: true },
        "monitor" => SourceSpec::Portal(CaptureKind::Monitor),
        "window" => SourceSpec::Portal(CaptureKind::Window),
        "virtual" => SourceSpec::Portal(CaptureKind::Virtual),
        s => match s.split_once(':') {
            Some(("monitor", c)) => SourceSpec::Chosen(beam_media::mutter::Target::Monitor(c.into())),
            Some(("window", id)) => SourceSpec::Chosen(beam_media::mutter::Target::Window(id.parse()?)),
            _ => bail!("unknown source {s}"),
        },
    };
    // A screen capture adds the sender's own scanout to glass-to-glass.
    let sender_refresh_ms = if source == "test" { 0.0 } else { 1000.0 / 60.0 };
    let (w, h) = parse_size(&a.value("--size")?.unwrap_or_else(|| "1920x1080".into()))?;
    let fps: u32 = a.value("--fps")?.map(|v| v.parse()).transpose()?.unwrap_or(60);
    let bitrate = parse_rate(&a.value("--bitrate")?.unwrap_or_else(|| "8M".into()))?;
    let (allow_hw, allow_sw) = hw_sw(a);
    let audio = match a.value("--audio")?.as_deref().unwrap_or("none") {
        "test" => Some(AudioSource::Test),
        "system" => Some(AudioSource::System),
        "none" => None,
        s => bail!("unknown audio source {s}"),
    };
    let opts = SenderOptions {
        name: hostname(),
        mode,
        source: src,
        codecs: parse_codecs(&a.value("--codecs")?.unwrap_or_else(|| "hevc,h264".into()))?,
        encoder: a.value("--encoder")?,
        allow_hw,
        allow_sw,
        width: w,
        height: h,
        fps,
        bitrate,
        min_bitrate: (bitrate / 8).max(500_000),
        max_bitrate: bitrate.saturating_mul(2),
        adaptive: !a.flag("--fixed-bitrate"),
        audio,
        duration: a.value("--duration")?.map(|v| v.parse::<f64>()).transpose()?.map(Duration::from_secs_f64),
        carriage: match a.value("--carriage")?.as_deref().unwrap_or("streams") {
            "streams" => Carriage::Streams,
            "datagrams" => Carriage::Datagrams,
            c => bail!("unknown carriage {c}"),
        },
        max_inflight: a.value("--max-inflight")?.map(|v| v.parse()).transpose()?.unwrap_or(6),
        deadline: Duration::from_millis(a.value("--deadline-ms")?.map(|v| v.parse()).transpose()?.unwrap_or(250)),
        input_control: None,
        input_offered: if a.flag("--allow-input") {
            input_class::POINTER | input_class::KEYBOARD | input_class::REMOTE_KEYS
        } else {
            0
        },
        hooks: Default::default(),
        verbose: !a.flag("-q"),
    };
    Ok((opts, sender_refresh_ms))
}

fn receiver_options(a: &mut Args) -> anyhow::Result<ReceiverOptions> {
    let sink = match a.value("--sink")?.as_deref().unwrap_or("auto") {
        "auto" => Sink::Auto,
        "fake" => Sink::Fake,
        s => Sink::Named(s.into()),
    };
    let (allow_hw, allow_sw) = hw_sw(a);
    Ok(ReceiverOptions {
        name: hostname(),
        sink,
        read_marks: a.flag("--marks"),
        decoder: a.value("--decoder")?,
        allow_hw,
        allow_sw,
        codecs: parse_codecs(&a.value("--codecs")?.unwrap_or_else(|| "hevc,h264".into()))?,
        audio_sink: a.value("--audio-sink")?,
        native: a
            .value("--native")?
            .map(|s| parse_size(&s))
            .transpose()?
            .map(|(w, h)| Resolution { width: w as u64, height: h as u64 }),
        input_wanted: input_class::POINTER | input_class::KEYBOARD | input_class::REMOTE_KEYS,
        synthetic_input: a.flag("--input-test"),
        media: !a.flag("--no-media"),
        media_files: false,
        hooks: Default::default(),
        verbose: !a.flag("-q"),
        warmup: Duration::from_secs(1),
    })
}

fn hostname() -> String {
    std::fs::read_to_string("/etc/hostname").map(|s| s.trim().to_string()).unwrap_or_else(|_| "luma".into())
}

fn probe() {
    for (what, hw_sw) in [("encoders", true), ("decoders", false)] {
        println!("{what}:");
        for codec in [Codec::H264, Codec::H265] {
            let list: Vec<(&str, bool)> = if hw_sw {
                codecs::encoders(codec, true, true).iter().map(|s| (s.element, s.hardware)).collect()
            } else {
                codecs::decoders(codec, true, true).iter().map(|s| (s.element, s.hardware)).collect()
            };
            for (e, hw) in list {
                println!("  {:<5} {:<14} {}", codec.name(), e, if hw { "hardware" } else { "software" });
            }
        }
    }
}

/// Read stdin lines on a thread; EOF just stops reading.
fn stdin_lines(mut f: impl FnMut(&str) + Send + 'static) {
    std::thread::spawn(move || {
        let mut line = String::new();
        while std::io::stdin().read_line(&mut line).is_ok_and(|n| n > 0) {
            f(&line);
            line.clear();
        }
    });
}

fn fmt_state(st: &beam_proto::PlaybackState) -> String {
    let f = |v: Option<f64>| v.map(|x| format!("{x:.2}")).unwrap_or_else(|| "-".into());
    let b = |v: Option<bool>| v.map(|x| x.to_string()).unwrap_or_else(|| "-".into());
    format!(
        "STATE position={} duration={} paused={} ended={} stalled={} volume={} muted={} rate={}",
        f(st.position), f(st.duration), b(st.paused), b(st.ended), b(st.stalled), f(st.volume), b(st.muted), f(st.playback_rate)
    )
}

async fn send_media(to: SocketAddr, pin: Option<[u8; 32]>, url: String, mime: String, paused: bool, start: Option<f64>) -> anyhow::Result<()> {
    let conn = quic::connect(to, beam_proto::ALPN, pin).await?;
    let (ctx, crx) = tokio::sync::mpsc::unbounded_channel();
    let keep = ctx.clone();
    stdin_lines(move |l| match MediaCommand::parse(l) {
        Some(c) => { let _ = ctx.send(c); }
        None if l.trim().is_empty() => {}
        None => eprintln!("send: unknown command {:?}", l.trim()),
    });
    let (stx, mut srx) = tokio::sync::mpsc::unbounded_channel();
    let printer = tokio::spawn(async move {
        while let Some(st) = srx.recv().await {
            println!("{}", fmt_state(&st));
        }
    });
    let initial = beam_proto::PlaybackControls { paused: Some(paused), seek: start, ..Default::default() };
    let source = beam_proto::PlaybackSource { url, mime };
    let r = media::run_sender(conn, source, Some(initial), crx, Some(stx)).await;
    drop(keep);
    let _ = printer.await;
    let r = r?;
    println!("MEDIA states={} end={:?}", r.states, r.end_reason);
    Ok(())
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("warn")).init();
    let mut raw: Vec<String> = std::env::args().skip(1).collect();
    if raw.is_empty() || raw[0] == "--help" || raw[0] == "-h" {
        print!("{USAGE}");
        return Ok(());
    }
    let cmd = raw.remove(0);
    let mut a = Args(raw);
    beam_media::init()?;
    match cmd.as_str() {
        "probe" => {
            a.done()?;
            probe();
        }
        "receive" => {
            let listen: SocketAddr = a.value("--listen")?.unwrap_or_else(|| "0.0.0.0:7450".into()).parse()?;
            let once = a.flag("--once");
            let opts = receiver_options(&mut a)?;
            a.done()?;
            let server = quic::Server::bind(listen, beam_proto::ALPN)?;
            println!("listening on {} fingerprint {}", server.local_addr(), quic::fingerprint_hex(&server.fingerprint()));
            loop {
                let conn = server.accept().await?;
                let label = format!("{}<-{}", hostname(), conn.0.remote_address().ip());
                eprintln!("recv: connection from {}", conn.0.remote_address());
                match receiver::run(conn, opts.clone()).await {
                    Ok(r) => println!("{}", r.summary(&label, 0.0)),
                    Err(e) => eprintln!("recv: session failed: {e:#}"),
                }
                if once {
                    break;
                }
            }
        }
        "send" => {
            let to: SocketAddr = a.value("--to")?.ok_or_else(|| anyhow!("--to is required"))?.parse()?;
            let pin = a
                .value("--pin")?
                .map(|p| quic::parse_fingerprint(&p).ok_or_else(|| anyhow!("bad fingerprint")))
                .transpose()?;
            if let Some(url) = a.value("--media")? {
                let mime = a.value("--mime")?.unwrap_or_default();
                let paused = a.flag("--paused");
                let start: Option<f64> = a.value("--start")?.map(|v| v.parse()).transpose()?;
                a.done()?;
                return send_media(to, pin, url, mime, paused, start).await;
            }
            let (mut opts, _) = sender_options(&mut a)?;
            a.done()?;
            if opts.input_offered != 0 {
                let (tx, rx) = tokio::sync::watch::channel(opts.input_offered);
                opts.input_control = Some(rx);
                let all = opts.input_offered;
                stdin_lines(move |l| match l.trim() {
                    "input off" => { let _ = tx.send(0); }
                    "input on" => { let _ = tx.send(all); }
                    _ => {}
                });
            }
            let conn = quic::connect(to, beam_proto::ALPN, pin).await?;
            let r = sender::run(conn, opts, Some(Box::new(LogInput(0)))).await?;
            println!(
                "SENDER codec={} encoder={}({}) sent={} dropped={} stale={} kf_req={} bitrate_changes={} final_bitrate={:.2}Mb/s inputs={} end={:?}",
                r.codec,
                r.encoder,
                if r.encoder_hw { "hw" } else { "sw" },
                r.frames_sent,
                r.frames_dropped,
                r.frames_stale,
                r.keyframe_requests,
                r.bitrate_changes,
                r.final_bitrate as f64 / 1e6,
                r.inputs,
                r.end_reason
            );
        }
        "bench" => {
            let (mut sopts, sender_refresh) = sender_options(&mut a)?;
            let mut ropts = receiver_options(&mut a)?;
            a.done()?;
            if sopts.duration.is_none() {
                sopts.duration = Some(Duration::from_secs(10));
            }
            if matches!(sopts.source, SourceSpec::Test { .. }) && ropts.sink == Sink::Fake {
                ropts.read_marks = true;
            }
            let server = quic::Server::bind("127.0.0.1:0".parse()?, beam_proto::ALPN)?;
            let addr = server.local_addr();
            let fp = server.fingerprint();
            let rx = tokio::spawn(async move {
                let conn = server.accept().await?;
                receiver::run(conn, ropts).await
            });
            let conn = quic::connect(addr, beam_proto::ALPN, Some(fp)).await?;
            let s = sender::run(conn, sopts, Some(Box::new(LogInput(0)))).await?;
            let mut r = rx.await??;
            r.encoder = format!("{}({})", s.encoder, if s.encoder_hw { "hw" } else { "sw" });
            println!("{}", r.summary("loopback", sender_refresh));
            println!(
                "SENDER encoder={}({}) sent={} dropped={} stale={} final_bitrate={:.2}Mb/s inputs={}",
                s.encoder,
                if s.encoder_hw { "hw" } else { "sw" },
                s.frames_sent,
                s.frames_dropped,
                s.frames_stale,
                s.final_bitrate as f64 / 1e6,
                s.inputs
            );
        }
        other => bail!("unknown command {other}\n{USAGE}"),
    }
    Ok(())
}
