// SPDX-License-Identifier: Apache-2.0
//! KeyMint HAL for a Luma Android instance. Registers IKeyMintDevice,
//! IRemotelyProvisionedComponent, ISecureClock and ISharedSecret, and sends
//! every call as a length-framed kmr-wire message to luma-keymint-broker on the
//! host, which passes it to the device's own TEE.
//!
//! Unlike the Cuttlefish HAL it derives from, it never sends boot info or
//! attestation IDs: the bootloader and the factory set those in the TEE, and
//! the broker refuses them.

use log::{error, info};
use std::ops::DerefMut;
use std::os::unix::net::UnixStream;
use std::panic;
use std::sync::{Arc, Mutex};
use std::time::Duration;

static SOCKET: &str = "/dev/socket/luma-keymint";
static INSTANCE: &str = "default";
static KM: &str = "android.hardware.security.keymint.IKeyMintDevice";
static RPC: &str = "android.hardware.security.keymint.IRemotelyProvisionedComponent";
static CLOCK: &str = "android.hardware.security.secureclock.ISecureClock";
static SECRET: &str = "android.hardware.security.sharedsecret.ISharedSecret";

#[derive(Debug)]
struct BrokerChannel(UnixStream);

impl kmr_hal::SerializedChannel for BrokerChannel {
    // The Trusty channel's limit, which the broker enforces for every backend.
    const MAX_SIZE: usize = 4000;

    fn execute(&mut self, serialized_req: &[u8]) -> binder::Result<Vec<u8>> {
        kmr_hal::write_msg(&mut self.0, serialized_req)?;
        kmr_hal::read_msg(&mut self.0)
    }
}

fn connect() -> UnixStream {
    // The broker may start after the instance; KeyMint has to wait for it.
    loop {
        match UnixStream::connect(SOCKET) {
            Ok(stream) => return stream,
            Err(e) => {
                error!("waiting for {SOCKET}: {e}");
                std::thread::sleep(Duration::from_secs(1));
            }
        }
    }
}

fn main() {
    android_logger::init_once(
        android_logger::Config::default()
            .with_tag("keymint-hal-luma")
            .with_max_level(log::LevelFilter::Info)
            .with_log_buffer(android_logger::LogId::System),
    );
    panic::set_hook(Box::new(|info| error!("{}", info)));
    binder::ProcessState::start_thread_pool();

    let channel = Arc::new(Mutex::new(BrokerChannel(connect())));
    if let Err(e) = kmr_hal::send_hal_info(channel.lock().unwrap().deref_mut()) {
        error!("failed to send HAL info: {e:?}");
    }

    let add = |name: &str, binder: binder::SpIBinder| {
        let full = format!("{name}/{INSTANCE}");
        binder::add_service(&full, binder).unwrap_or_else(|e| panic!("register {full}: {e:?}"));
    };
    add(KM, kmr_hal::keymint::Device::new_as_binder(channel.clone()).as_binder());
    add(RPC, kmr_hal::rpc::Device::new_as_binder(channel.clone()).as_binder());
    add(CLOCK, kmr_hal::secureclock::Device::new_as_binder(channel.clone()).as_binder());
    add(SECRET, kmr_hal::sharedsecret::Device::new_as_binder(channel).as_binder());
    info!("KeyMint HAL registered; serving through {SOCKET}");
    binder::ProcessState::join_thread_pool();
}
