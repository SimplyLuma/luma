// SPDX-License-Identifier: Apache-2.0
//! luma-keymint-broker: gives an Android instance the device's own TEE KeyMint.
//!
//! An instance runs AOSP's KeyMint HAL with `kmr_hal::MessageChannel` pointed at
//! a Unix socket (the Cuttlefish guest HAL with a different path). The broker
//! reads each length-framed `PerformOpReq`, applies `policy`, and passes it to
//! the device's TEE backend. Attestation therefore reports the device's real
//! root of trust; the broker has no way to set or change it.
//!
//!   luma-keymint-broker probe --backend trusty:/dev/trusty-ipc-dev0
//!   luma-keymint-broker serve --backend trusty --socket /run/luma-keymint/rcs.sock --allow-uid 0

mod backend;
mod policy;
mod wire;

use std::collections::HashMap;
use std::io;
use std::os::unix::net::{UnixListener, UnixStream};
use std::sync::{Arc, Mutex};

use backend::Backend;
use policy::Decision;

struct Broker {
    backend: Box<dyn Backend>,
    once: HashMap<u32, Vec<u8>>,
}

impl Broker {
    fn handle(&mut self, req: &[u8]) -> Vec<u8> {
        let code = wire::opcode(req);
        match policy::decide(code) {
            Decision::Malformed => wire::error_response(wire::ERROR_INVALID_ARGUMENT),
            Decision::Refuse(why) => {
                eprintln!("refused opcode {:#x}: {why}", code.unwrap_or(0));
                wire::error_response(wire::ERROR_UNIMPLEMENTED)
            }
            Decision::Once => {
                let code = code.unwrap();
                match self.once.get(&code) {
                    Some(seen) if seen == req => wire::empty_success(code),
                    Some(_) => {
                        eprintln!("refused opcode {code:#x}: differs from the value already sent this boot");
                        wire::error_response(wire::ERROR_INVALID_ARGUMENT)
                    }
                    None => {
                        let rsp = self.forward(req);
                        if wire::response_error(&rsp) == Some(0) {
                            self.once.insert(code, req.to_vec());
                        }
                        rsp
                    }
                }
            }
            Decision::Forward => self.forward(req),
        }
    }

    fn forward(&mut self, req: &[u8]) -> Vec<u8> {
        if req.len() > wire::MAX_REQUEST {
            return wire::error_response(wire::ERROR_INVALID_ARGUMENT);
        }
        match self.backend.execute(req) {
            Ok(rsp) => rsp,
            Err(e) => {
                eprintln!("backend error: {e}");
                // KeyMint ErrorCode::SECURE_HW_COMMUNICATION_FAILED
                wire::error_response(-49)
            }
        }
    }
}

#[cfg(target_os = "linux")]
fn peer_uid(stream: &UnixStream) -> io::Result<u32> {
    use std::os::fd::AsRawFd;
    #[repr(C)]
    struct Ucred { pid: i32, uid: u32, gid: u32 }
    extern "C" {
        fn getsockopt(fd: i32, level: i32, name: i32, value: *mut Ucred, len: *mut u32) -> i32;
    }
    const SOL_SOCKET: i32 = 1;
    const SO_PEERCRED: i32 = 17;
    let mut cred = Ucred { pid: 0, uid: u32::MAX, gid: 0 };
    let mut len = std::mem::size_of::<Ucred>() as u32;
    // SAFETY: valid socket fd and a correctly sized out-parameter.
    if unsafe { getsockopt(stream.as_raw_fd(), SOL_SOCKET, SO_PEERCRED, &mut cred, &mut len) } < 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(cred.uid)
}

#[cfg(not(target_os = "linux"))]
fn peer_uid(_stream: &UnixStream) -> io::Result<u32> {
    Err(io::Error::new(io::ErrorKind::Unsupported, "peer credentials need Linux"))
}

fn serve_client(mut stream: UnixStream, broker: Arc<Mutex<Broker>>) -> io::Result<()> {
    loop {
        let req = match wire::read_msg(&mut stream, wire::MAX_REQUEST) {
            Ok(req) => req,
            Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => return Ok(()),
            Err(e) => return Err(e),
        };
        let rsp = broker.lock().unwrap().handle(&req);
        wire::write_msg(&mut stream, &rsp)?;
    }
}

fn arg(args: &[String], name: &str) -> Option<String> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).cloned()
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn main() -> io::Result<()> {
    let args: Vec<String> = std::env::args().collect();
    let backend_spec = arg(&args, "--backend").unwrap_or_else(|| "trusty".into());
    match args.get(1).map(String::as_str) {
        Some("probe") => {
            // Read-only: hardware info from IKeyMintDevice and IRemotelyProvisionedComponent.
            let mut backend = backend::open(&backend_spec)?;
            println!("backend: {}", backend.describe());
            for (name, code) in [("keymint.getHardwareInfo", wire::op::DEVICE_GET_HARDWARE_INFO),
                                 ("rpc.getHardwareInfo", wire::op::RPC_GET_HARDWARE_INFO)] {
                match backend.execute(&wire::empty_request(code)) {
                    Ok(rsp) => println!("{name}: error={:?} response={}", wire::response_error(&rsp), hex(&rsp)),
                    Err(e) => println!("{name}: failed: {e}"),
                }
            }
            Ok(())
        }
        Some("serve") => {
            let socket = arg(&args, "--socket")
                .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "--socket is required"))?;
            let allowed: Vec<u32> = args.windows(2).filter(|w| w[0] == "--allow-uid")
                .filter_map(|w| w[1].parse().ok()).collect();
            if allowed.is_empty() {
                return Err(io::Error::new(io::ErrorKind::InvalidInput, "at least one --allow-uid is required"));
            }
            let broker = Arc::new(Mutex::new(Broker { backend: backend::open(&backend_spec)?, once: HashMap::new() }));
            let _ = std::fs::remove_file(&socket);
            let listener = UnixListener::bind(&socket)?;
            // Access control is the peer-uid check below, not the file mode: the instance's HAL
            // runs as an Android uid (nobody, 9999 on a non-userns container) that owns no host
            // file, so the socket has to be connectable by any uid.
            {
                use std::os::unix::fs::PermissionsExt;
                std::fs::set_permissions(&socket, std::fs::Permissions::from_mode(0o666))?;
            }
            eprintln!("serving {} on {socket}", broker.lock().unwrap().backend.describe());
            for stream in listener.incoming() {
                let stream = stream?;
                match peer_uid(&stream) {
                    Ok(uid) if allowed.contains(&uid) => {
                        let broker = broker.clone();
                        std::thread::spawn(move || {
                            if let Err(e) = serve_client(stream, broker) {
                                eprintln!("client error: {e}");
                            }
                        });
                    }
                    Ok(uid) => eprintln!("refused connection from uid {uid}"),
                    Err(e) => eprintln!("refused connection: {e}"),
                }
            }
            Ok(())
        }
        _ => {
            eprintln!("usage: luma-keymint-broker probe|serve --backend trusty[:DEVICE] [--socket PATH --allow-uid UID]");
            std::process::exit(2);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Fake(Vec<Vec<u8>>);
    impl Backend for Fake {
        fn execute(&mut self, req: &[u8]) -> io::Result<Vec<u8>> {
            self.0.push(req.to_vec());
            Ok(wire::empty_success(wire::opcode(req).unwrap()))
        }
        fn describe(&self) -> String { "fake".into() }
    }

    #[test]
    fn hal_info_goes_to_the_tee_once() {
        let mut broker = Broker { backend: Box::new(Fake(Vec::new())), once: HashMap::new() };
        let info = [0x82, 0x18, 0x81, 0x83, 0x01, 0x02, 0x03];
        let other = [0x82, 0x18, 0x81, 0x83, 0x09, 0x02, 0x03];
        assert_eq!(wire::response_error(&broker.handle(&info)), Some(0));
        assert_eq!(wire::response_error(&broker.handle(&info)), Some(0));
        assert_eq!(wire::response_error(&broker.handle(&other)), Some(wire::ERROR_INVALID_ARGUMENT));
        assert_eq!(wire::response_error(&broker.handle(&[0x82, 0x18, 0x82, 0x80])), Some(wire::ERROR_UNIMPLEMENTED));
    }
}
