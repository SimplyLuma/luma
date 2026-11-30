// SPDX-License-Identifier: GPL-3.0-or-later
//! luma-nearby-bridge-quickshare: Quick Share (LAN) behind the Hand bridge/1 contract (docs/nearby/bridges.md).

use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

mod ble;

use rqs_lib::channel::{ChannelAction, ChannelDirection, ChannelMessage, TransferType};
use rqs_lib::{DeviceType, EndpointInfo, OutboundPayload, SendInfo, State, Visibility, RQS};
use serde_json::{json, Value};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::sync::{broadcast, mpsc};

const MAX_LINE: usize = 1 << 20;
/// TCP port the bridge listens on (opened by the luma-nearby firewalld service).
const QS_PORT: u32 = 53533;

#[derive(Clone)]
struct Peer {
    name: String,
    addr: String,
}

#[derive(Default)]
struct Shared {
    peers: HashMap<String, Peer>,
    outbound: HashSet<String>,
    offered: HashSet<String>,
    finished: HashSet<String>,
    progress: HashMap<String, u64>,
    before: HashMap<String, HashSet<String>>,
}

type Out = mpsc::UnboundedSender<Value>;

pub fn kind_of(t: &DeviceType) -> &'static str {
    match t {
        DeviceType::Phone => "phone",
        DeviceType::Tablet => "tablet",
        DeviceType::Laptop => "computer",
        DeviceType::Unknown => "unknown",
    }
}

pub fn device_type_of(kind: &str) -> DeviceType {
    match kind {
        "phone" => DeviceType::Phone,
        "tablet" => DeviceType::Tablet,
        "computer" => DeviceType::Laptop,
        _ => DeviceType::Unknown,
    }
}

/// Quick Share carries the name in one length byte; keep it short and on a char boundary.
pub fn clamp_name(name: &str) -> String {
    let mut out = String::new();
    for c in name.chars().filter(|c| !c.is_control()) {
        if out.len() + c.len_utf8() > 60 {
            break;
        }
        out.push(c);
    }
    if out.is_empty() {
        "Luma".into()
    } else {
        out
    }
}

pub fn peer_event(e: &EndpointInfo) -> Option<Value> {
    let id = format!("quickshare:{}", e.id);
    if e.present == Some(false) {
        return Some(json!({"ev":"peer-lost","id":id}));
    }
    let name = e.name.clone()?;
    let kind = e.rtype.as_ref().map(kind_of).unwrap_or("unknown");
    Some(json!({"ev":"peer","peer":{"id":id,"name":name,"kind":kind,"addr":e.ip.clone().unwrap_or_default()}}))
}

fn mime(name: &str) -> String {
    mime_guess::from_path(name).first_or_octet_stream().essence_str().to_string()
}

fn listing(dir: &Path) -> HashSet<String> {
    std::fs::read_dir(dir)
        .map(|it| it.filter_map(Result::ok).filter_map(|e| e.file_name().into_string().ok()).collect())
        .unwrap_or_default()
}

fn handle_lib(msg: ChannelMessage, staging: &Path, st: &Mutex<Shared>, out: &Out) {
    if msg.direction != ChannelDirection::LibToFront {
        return;
    }
    let (Some(state), Some(rtype)) = (msg.state.clone(), msg.rtype.clone()) else { return };
    let id = msg.id.clone();
    let mut s = st.lock().unwrap();
    if s.finished.contains(&id) {
        return;
    }
    let meta = msg.meta.clone().unwrap_or_default();
    let terminal = |s: &mut Shared, outcome: &str, reason: Option<&str>| {
        s.finished.insert(id.clone());
        s.before.remove(&id);
        let mut v = json!({"ev":"done","id":id,"outcome":outcome});
        if let Some(r) = reason {
            v["reason"] = json!(r);
        }
        let _ = out.send(v);
    };
    match (rtype, state) {
        (TransferType::Inbound, State::WaitingForUserConsent) => {
            if !s.offered.insert(id.clone()) {
                return;
            }
            let (name, kind) = meta
                .source
                .as_ref()
                .map(|r| (r.name.clone(), kind_of(&r.device_type)))
                .unwrap_or_else(|| ("Quick Share device".into(), "unknown"));
            let files = meta.files.clone().unwrap_or_default();
            let single = files.len() == 1;
            let items: Vec<Value> = files
                .iter()
                .map(|f| {
                    let mut v = json!({"name":f,"mime":mime(f)});
                    if single {
                        v["size"] = json!(meta.total_bytes);
                    }
                    v
                })
                .collect();
            let mut v = json!({"ev":"offer","id":id,
                "peer":{"id":format!("quickshare:{}", name),"name":name,"kind":kind,"addr":""},
                "items":items});
            if let Some(t) = meta.text_description.clone().or(meta.text_payload.clone()) {
                v["preview"] = json!({"text": t});
            }
            if let Some(pin) = meta.pin_code.clone() {
                v["peer"]["hint"] = json!({"pin": pin});
            }
            s.before.insert(id.clone(), listing(staging));
            let _ = out.send(v);
        }
        (_, State::ReceivingFiles) | (_, State::SendingFiles) => {
            let last = s.progress.get(&id).copied().unwrap_or(0);
            if meta.total_bytes > 0 && (meta.ack_bytes >= last + (256 << 10) || meta.ack_bytes == meta.total_bytes) {
                s.progress.insert(id.clone(), meta.ack_bytes);
                let _ = out.send(json!({"ev":"progress","id":id,"done":meta.ack_bytes,"total":meta.total_bytes}));
            }
        }
        (TransferType::Inbound, State::Finished) => {
            let before = s.before.remove(&id).unwrap_or_default();
            let mut taken: HashSet<String> = s.before.values().flatten().cloned().collect();
            taken.extend(before);
            let mut files: Vec<Value> = listing(staging)
                .into_iter()
                .filter(|n| !taken.contains(n))
                .map(|n| {
                    let size = std::fs::metadata(staging.join(&n)).map(|m| m.len()).unwrap_or(0);
                    json!({"path":n,"name":n,"mime":mime(&n),"size":size})
                })
                .collect();
            files.sort_by(|a, b| a["path"].as_str().cmp(&b["path"].as_str()));
            let texts: Vec<String> = meta.text_payload.clone().into_iter().collect();
            s.finished.insert(id.clone());
            let _ = out.send(json!({"ev":"received","id":id,"files":files,"texts":texts}));
        }
        (TransferType::Outbound, State::Finished) => terminal(&mut s, "sent", None),
        (_, State::Rejected) => terminal(&mut s, "declined", None),
        (_, State::Cancelled) => terminal(&mut s, "cancelled", None),
        (_, State::Disconnected) => terminal(&mut s, "failed", Some("peer closed")),
        _ => {}
    }
}

fn staging_arg() -> Result<PathBuf, String> {
    let args: Vec<String> = std::env::args().collect();
    let pos = args.iter().position(|a| a == "--staging").ok_or("usage: luma-nearby-bridge-quickshare --staging <dir>")?;
    let dir = PathBuf::from(args.get(pos + 1).ok_or("--staging needs a directory")?);
    if !dir.is_dir() {
        return Err(format!("staging directory {} does not exist", dir.display()));
    }
    Ok(dir)
}

#[tokio::main]
async fn main() {
    let filter = std::env::var("RUST_LOG").unwrap_or_else(|_| "info,mdns_sd=error".into());
    tracing_subscriber::fmt().with_writer(std::io::stderr).with_ansi(false).with_env_filter(filter).init();
    let staging = match staging_arg() {
        Ok(d) => d,
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(2);
        }
    };
    let (out, mut out_rx) = mpsc::unbounded_channel::<Value>();
    let writer = tokio::spawn(async move {
        let mut stdout = tokio::io::stdout();
        while let Some(v) = out_rx.recv().await {
            let mut line = v.to_string();
            line.push('\n');
            if stdout.write_all(line.as_bytes()).await.is_err() || stdout.flush().await.is_err() {
                break;
            }
        }
    });

    let st = Arc::new(Mutex::new(Shared::default()));
    let mut rqs: Option<RQS> = None;
    let mut send_tx: Option<mpsc::Sender<SendInfo>> = None;
    let mut fast_init: Option<ble::FastInit> = None;
    let mut lines = BufReader::new(tokio::io::stdin()).lines();

    while let Ok(Some(line)) = lines.next_line().await {
        if line.len() > MAX_LINE {
            let _ = out.send(json!({"ev":"error","reason":"line too long"}));
            continue;
        }
        let Ok(msg) = serde_json::from_str::<Value>(&line) else {
            let _ = out.send(json!({"ev":"error","reason":"not JSON"}));
            continue;
        };
        let op = msg["op"].as_str().unwrap_or("");
        if op != "start" && rqs.is_none() {
            let _ = out.send(json!({"ev":"error","reason":"start first"}));
            continue;
        }
        match op {
            "start" => {
                if rqs.is_some() {
                    continue;
                }
                if msg["v"].as_u64() != Some(1) {
                    let _ = out.send(json!({"ev":"error","reason":"unsupported contract version"}));
                    continue;
                }
                let name = clamp_name(msg["name"].as_str().unwrap_or(""));
                rqs_lib::set_device_identity(name, device_type_of(msg["kind"].as_str().unwrap_or("")));
                let vis = if msg["receive"].as_bool().unwrap_or(false) { Visibility::Visible } else { Visibility::Invisible };
                // The fixed port is the one the luma-nearby firewalld service opens; a second
                // bridge on the same host (tests) falls back to any free port.
                let mut r = RQS::new(vis, Some(QS_PORT), Some(staging.clone()));
                let mut started = r.run().await;
                if started.as_ref().is_err_and(|e| {
                    e.downcast_ref::<std::io::Error>().is_some_and(|e| e.kind() == std::io::ErrorKind::AddrInUse)
                }) {
                    r = RQS::new(vis, None, Some(staging.clone()));
                    started = r.run().await;
                }
                match started {
                    Ok((tx, _)) => send_tx = Some(tx),
                    Err(e) => {
                        let _ = out.send(json!({"ev":"error","reason":format!("start failed: {e}")}));
                        break;
                    }
                }
                let mut lib_rx = r.message_sender.subscribe();
                let (st2, out2, staging2) = (st.clone(), out.clone(), staging.clone());
                tokio::spawn(async move {
                    loop {
                        match lib_rx.recv().await {
                            Ok(m) => handle_lib(m, &staging2, &st2, &out2),
                            Err(broadcast::error::RecvError::Lagged(_)) => continue,
                            Err(_) => break,
                        }
                    }
                });
                rqs = Some(r);
                let _ = out.send(json!({"ev":"ready","v":1,"bridge":"quickshare",
                    "version":env!("CARGO_PKG_VERSION"),"caps":["send","receive"]}));
            }
            "reach" => {
                let vis = if msg["receive"].as_bool().unwrap_or(false) { Visibility::Visible } else { Visibility::Invisible };
                rqs.as_mut().unwrap().change_visibility(vis);
            }
            "discover" => {
                let r = rqs.as_mut().unwrap();
                r.stop_discovery();
                let on = msg["on"].as_bool().unwrap_or(false);
                // BLE fast-init only while discovering, as rqs_lib does with its bluer advertiser.
                match (on, fast_init.is_some()) {
                    (true, false) => match ble::FastInit::start().await {
                        Ok(Some(f)) => {
                            eprintln!("quickshare: BLE fast-init on {}", f.adapter());
                            fast_init = Some(f);
                        }
                        Ok(None) => eprintln!("quickshare: no powered Bluetooth adapter, mDNS only"),
                        Err(e) => eprintln!("quickshare: BLE fast-init unavailable: {e}"),
                    },
                    (false, true) => fast_init.take().unwrap().stop().await,
                    _ => {}
                }
                if on {
                    let (tx, mut rx) = broadcast::channel::<EndpointInfo>(64);
                    if let Err(e) = r.discovery(tx) {
                        let _ = out.send(json!({"ev":"error","reason":format!("discovery: {e}")}));
                        continue;
                    }
                    let (st2, out2) = (st.clone(), out.clone());
                    tokio::spawn(async move {
                        loop {
                            match rx.recv().await {
                                Ok(e) => {
                                    let id = format!("quickshare:{}", e.id);
                                    if let (Some(ip), Some(port), Some(name)) = (&e.ip, &e.port, &e.name) {
                                        st2.lock().unwrap().peers.insert(id.clone(), Peer { name: name.clone(), addr: format!("{ip}:{port}") });
                                    }
                                    if e.present == Some(false) {
                                        st2.lock().unwrap().peers.remove(&id);
                                    }
                                    if let Some(v) = peer_event(&e) {
                                        let _ = out2.send(v);
                                    }
                                }
                                Err(broadcast::error::RecvError::Lagged(_)) => continue,
                                Err(_) => break,
                            }
                        }
                    });
                }
            }
            "send" => {
                let id = msg["id"].as_str().unwrap_or("").to_string();
                let peer = msg["peer"].as_str().unwrap_or("");
                let found = st.lock().unwrap().peers.get(peer).cloned();
                let items = msg["items"].as_array().cloned().unwrap_or_default();
                let fail = |reason: &str| {
                    let _ = out.send(json!({"ev":"done","id":id,"outcome":"failed","reason":reason}));
                };
                let Some(p) = found else { fail("unknown peer"); continue };
                if items.is_empty() || items.iter().any(|i| i["path"].as_str().is_none()) {
                    fail("this bridge sends files only");
                    continue;
                }
                let paths: Vec<String> = items.iter().filter_map(|i| i["path"].as_str().map(String::from)).collect();
                st.lock().unwrap().outbound.insert(id.clone());
                let si = SendInfo { id: id.clone(), name: p.name, addr: p.addr, ob: OutboundPayload::Files(paths) };
                if send_tx.as_ref().unwrap().send(si).await.is_err() {
                    fail("service stopped");
                }
            }
            "answer" | "cancel" => {
                let id = msg["id"].as_str().unwrap_or("").to_string();
                let action = match (op, msg["decision"].as_str()) {
                    ("cancel", _) => ChannelAction::CancelTransfer,
                    (_, Some("accept")) => ChannelAction::AcceptTransfer,
                    _ => ChannelAction::RejectTransfer,
                };
                let _ = rqs.as_ref().unwrap().message_sender.send(ChannelMessage {
                    id,
                    direction: ChannelDirection::FrontToLib,
                    action: Some(action),
                    ..Default::default()
                });
            }
            other => {
                let _ = out.send(json!({"ev":"error","reason":format!("unknown op {other}")}));
            }
        }
    }
    if let Some(f) = fast_init.take() {
        f.stop().await;
    }
    if let Some(mut r) = rqs {
        r.stop().await;
    }
    drop(out);
    let _ = writer.await;
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ep(present: Option<bool>) -> EndpointInfo {
        EndpointInfo {
            fullname: "x".into(),
            id: "AB12".into(),
            name: Some("Pixel".into()),
            ip: Some("192.168.1.4".into()),
            port: Some("4000".into()),
            rtype: Some(DeviceType::Phone),
            present,
        }
    }

    #[test]
    fn peer_and_lost() {
        let v = peer_event(&ep(Some(true))).unwrap();
        assert_eq!(v["ev"], "peer");
        assert_eq!(v["peer"]["id"], "quickshare:AB12");
        assert_eq!(v["peer"]["kind"], "phone");
        assert_eq!(peer_event(&ep(Some(false))).unwrap()["ev"], "peer-lost");
    }

    #[test]
    fn names_are_clamped() {
        assert_eq!(clamp_name(""), "Luma");
        assert_eq!(clamp_name("a\nb"), "ab");
        let long = "é".repeat(100);
        let c = clamp_name(&long);
        assert!(c.len() <= 60 && c.is_char_boundary(c.len()));
    }

    #[test]
    fn kinds_round_trip() {
        for k in ["phone", "tablet", "computer", "unknown"] {
            assert_eq!(kind_of(&device_type_of(k)), k);
        }
    }

    #[test]
    fn outbound_terminal_once() {
        let st = Mutex::new(Shared::default());
        let (tx, mut rx) = mpsc::unbounded_channel();
        let m = |state| ChannelMessage {
            id: "t1".into(),
            direction: ChannelDirection::LibToFront,
            rtype: Some(TransferType::Outbound),
            state: Some(state),
            ..Default::default()
        };
        handle_lib(m(State::Finished), Path::new("/nonexistent"), &st, &tx);
        handle_lib(m(State::Disconnected), Path::new("/nonexistent"), &st, &tx);
        assert_eq!(rx.try_recv().unwrap()["outcome"], "sent");
        assert!(rx.try_recv().is_err());
    }
}
