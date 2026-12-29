// SPDX-License-Identifier: Apache-2.0
//! A built-in `beam` cast between two daemons on private buses, with a stand-in engine on both sides: room
//! code (wrong, then right), approval on the receiver, the engine socket carried over QUIC both ways
//! (reliable bytes spanning packets, datagrams, 0x80 stats), Stop reaching both engines, and wrong codes
//! counted across casts.

use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine as _;
use rand::RngCore;

const BIN: &str = env!("CARGO_BIN_EXE_luma-nearbyd");
const ENGINE: &str = env!("CARGO_BIN_EXE_luma-nearby-fake-engine");

fn b64(b: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(b)
}

fn random32() -> [u8; 32] {
    let mut b = [0u8; 32];
    rand::rngs::OsRng.fill_bytes(&mut b);
    b
}

struct Node {
    name: String,
    bus: String,
    state: PathBuf,
    out: PathBuf,
    public: [u8; 32],
    contacts_token: [u8; 32],
    procs: Vec<Child>,
}

impl Node {
    fn new(root: &Path, name: &str) -> Node {
        let state = root.join(name);
        let out = root.join(format!("{name}-engine"));
        std::fs::create_dir_all(&state).unwrap();
        std::fs::create_dir_all(&out).unwrap();
        let secret = random32();
        let public = ed25519_dalek::SigningKey::from_bytes(&secret).verifying_key().to_bytes();
        let contacts_token = random32();
        let keys = serde_json::json!({"v": 1, "transport": b64(&secret), "mine_token": b64(&random32()), "contacts_token": b64(&contacts_token)});
        std::fs::write(state.join("keys.json"), keys.to_string()).unwrap();
        let socket = root.join(format!("{name}.bus"));
        let mut dbus = Command::new("dbus-daemon")
            .args(["--session", "--nofork", "--nopidfile", "--print-address", &format!("--address=unix:path={}", socket.display())])
            .stdout(Stdio::piped())
            .spawn()
            .expect("dbus-daemon");
        let mut line = String::new();
        BufReader::new(dbus.stdout.take().unwrap()).read_line(&mut line).unwrap();
        Node { name: name.into(), bus: line.trim().into(), state, out, public, contacts_token, procs: vec![dbus] }
    }

    /// A saved (paired earlier) device: trust "known", found by its contacts token, approval required.
    fn trust_known(&self, other: &Node) {
        let t = serde_json::json!({"v": 1, "peers": [{"key": b64(&other.public), "name": other.name, "trust": "known", "kind": "computer", "token_keys": [b64(&other.contacts_token)], "source": "saved"}]});
        std::fs::write(self.state.join("trust.json"), t.to_string()).unwrap();
    }

    fn start(&mut self, disc: &Path) {
        let child = Command::new(BIN)
            .env("DBUS_SESSION_BUS_ADDRESS", &self.bus)
            .env("LUMA_NEARBY_STATE_DIR", &self.state)
            .env("LUMA_NEARBY_DISCOVERY", format!("dir:{}", disc.display()))
            .env("LUMA_NEARBY_NAME", &self.name)
            .env("LUMA_NEARBY_KIND", "computer")
            .env("LUMA_BEAM_ENGINE", ENGINE)
            .env("LUMA_FAKE_ENGINE_OUT", &self.out)
            .spawn()
            .expect("luma-nearbyd");
        self.procs.push(child);
    }

    fn cli(&self, args: &[&str]) -> String {
        let o = Command::new(BIN).args(args).env("DBUS_SESSION_BUS_ADDRESS", &self.bus).output().unwrap();
        assert!(o.status.success(), "luma-nearby {args:?}: {}", String::from_utf8_lossy(&o.stderr));
        String::from_utf8_lossy(&o.stdout).to_string()
    }

    fn engine(&self, role: &str) -> serde_json::Value {
        std::fs::read_to_string(self.out.join(format!("{role}.json"))).ok().and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(serde_json::Value::Null)
    }
}

impl Drop for Node {
    fn drop(&mut self) {
        for p in self.procs.iter_mut().rev() {
            let _ = p.kill();
            let _ = p.wait();
        }
    }
}

fn until<T>(secs: u64, what: &str, mut f: impl FnMut() -> Option<T>) -> T {
    let deadline = Instant::now() + Duration::from_secs(secs);
    loop {
        if let Some(v) = f() {
            return v;
        }
        assert!(Instant::now() < deadline, "timed out: {what}");
        std::thread::sleep(Duration::from_millis(200));
    }
}

fn token<'a>(line: &'a str, prefix: &str) -> Option<&'a str> {
    let i = line.find(prefix)?;
    let rest = &line[i..];
    let end = rest.find(|c: char| !(c.is_ascii_alphanumeric() || c == '-' || c == '_' || c == '/')).unwrap_or(rest.len());
    Some(&rest[..end])
}

#[test]
fn beam_cast_through_engine() {
    let root = std::env::temp_dir().join(format!("nearby-beam-engine-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    let disc = root.join("disc");
    std::fs::create_dir_all(&disc).unwrap();
    let mut a = Node::new(&root, "Alpha");
    let mut b = Node::new(&root, "Bravo");
    a.trust_known(&b);
    b.trust_known(&a);
    a.start(&disc);
    b.start(&disc);
    until(15, "Bravo up", || Command::new(BIN).arg("status").env("DBUS_SESSION_BUS_ADDRESS", &b.bus).output().ok().filter(|o| o.status.success()));
    b.cli(&["receiver", "on"]);
    b.cli(&["receiver", "code", "on"]);
    let code = b.cli(&["receiver", "new-code"]).trim().to_string();
    assert_eq!(code.len(), 4, "room code {code:?}");

    // Screens live while someone discovers: this holds discovery for the rest of the test.
    let holder = Command::new(BIN).args(["screens", "600"]).env("DBUS_SESSION_BUS_ADDRESS", &a.bus).stdout(Stdio::null()).spawn().unwrap();
    a.procs.push(holder);
    let screen = until(30, "Bravo as a beam screen", || {
        let out = Command::new(BIN).args(["screens", "2"]).env("DBUS_SESSION_BUS_ADDRESS", &a.bus).output().ok()?;
        let out = String::from_utf8_lossy(&out.stdout).to_string();
        out.lines().find(|l| l.contains("Bravo") && l.contains("beam")).and_then(|l| token(l, "scr-")).map(str::to_string)
    });

    let mut cast = Command::new(BIN)
        .args(["cast", &screen, "mirror", "-", "monitor=TEST-1"])
        .env("DBUS_SESSION_BUS_ADDRESS", &a.bus)
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let (tx, rx) = std::sync::mpsc::channel::<String>();
    let stdout = cast.stdout.take().unwrap();
    std::thread::spawn(move || {
        for l in BufReader::new(stdout).lines().map_while(Result::ok) {
            let _ = tx.send(l);
        }
    });
    let next = |want: &str| -> String {
        loop {
            let l = rx.recv_timeout(Duration::from_secs(40)).unwrap_or_else(|_| panic!("no {want:?} from luma-nearby cast"));
            if l.starts_with(want) {
                return l;
            }
            assert!(!l.starts_with("ended"), "cast ended early: {l}");
        }
    };
    let session = next("/org/projectluma/Beam1/");
    next("needs-code");
    let wrong = if code == "0000" { "1111" } else { "0000" };
    a.cli(&["code", &session, wrong]);
    next("needs-code");
    a.cli(&["code", &session, &code]);
    next("waiting-approval");
    let req = until(10, "approval request on Bravo", || token(&b.cli(&["requests"]), "req-").map(str::to_string));
    b.cli(&["respond", &req, "allow"]);
    next("active");

    let r = until(20, "bytes through both engines", || {
        let (r, s) = (b.engine("receiver"), a.engine("sender"));
        let done = r["reliable_ok"] == true && r["datagrams"].as_u64() >= Some(1) && r["local_stats"].as_u64() >= Some(1) && s["input_bytes"] == 1000;
        done.then_some(r)
    });
    assert_eq!(r["peer_name"], "Alpha");
    assert_eq!(r["mode"], "mirror");
    assert!(r["max_datagram"].as_u64().unwrap() > 1000, "max_datagram {}", r["max_datagram"]);

    a.cli(&["stop", &session]);
    next("ended stopped");
    let _ = cast.wait();
    until(10, "both engines stopped", || (a.engine("sender")["stopped"] == "stopped" && b.engine("receiver")["stopped"] == "stopped-by-peer").then_some(()));

    // Wrong codes count across casts: after the fifth, a new cast isn't even asked for one.
    let try_codes = |codes: &[&str]| -> (usize, String) {
        let mut cast = Command::new("timeout").args(["60", BIN, "cast", &screen, "mirror", "-", "monitor=TEST-1"]).env("DBUS_SESSION_BUS_ADDRESS", &a.bus).stdout(Stdio::piped()).spawn().unwrap();
        let (mut session, mut asked, mut codes) = (String::new(), 0, codes.iter());
        let mut end = String::new();
        for l in BufReader::new(cast.stdout.take().unwrap()).lines().map_while(Result::ok) {
            if l.starts_with("/org/projectluma/Beam1/") {
                session = l;
            } else if l.starts_with("needs-code") {
                asked += 1;
                match codes.next() {
                    Some(c) => a.cli(&["code", &session, c]),
                    None => a.cli(&["stop", &session]),
                };
            } else if l.starts_with("ended") {
                end = l;
                break;
            }
        }
        let _ = cast.wait();
        (asked, end)
    };
    let (asked, end) = try_codes(&[wrong, wrong, wrong]);
    assert_eq!((asked, end.starts_with("ended stopped")), (4, true), "{end}");
    let (asked, end) = try_codes(&[wrong, wrong]);
    assert_eq!((asked, end.starts_with("ended declined")), (2, true), "{end}");
    let (asked, end) = try_codes(&[&code]);
    assert_eq!((asked, end.starts_with("ended declined")), (0, true), "{end}");
    drop(a);
    drop(b);
    let _ = std::fs::remove_dir_all(&root);
}
