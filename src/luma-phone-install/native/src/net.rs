// SPDX-License-Identifier: Apache-2.0
//! Downloads on a thread of their own, so the next piece arrives while the
//! phone takes this one.

use luma_phone_install::host::{Net, NetError};
use sha2::{Digest, Sha256};
use std::sync::{Arc, Mutex};
use std::task::{Poll, Waker};
use std::time::Duration;

pub struct NativeNet(ureq::Agent);

impl Default for NativeNet {
    fn default() -> Self {
        // Fails only where another part of the program has set one already.
        // ring has no post-quantum key exchange; the signatures protect what is downloaded.
        #[allow(deprecated)]
        let _ = rustls::crypto::ring::default_provider().install_default();
        let c = ureq::Agent::config_builder()
            .http_status_as_error(false)
            .user_agent(concat!("luma-phone-install/", env!("CARGO_PKG_VERSION")))
            .timeout_connect(Some(Duration::from_secs(15)))
            .timeout_recv_response(Some(Duration::from_secs(30)))
            .timeout_recv_body(Some(Duration::from_secs(300)))
            .build();
        NativeNet(c.into())
    }
}

fn get(agent: &ureq::Agent, url: &str, range: Option<(u64, u64)>, max: u64) -> Result<Vec<u8>, NetError> {
    let later = |e: ureq::Error| NetError::Later(e.to_string());
    let mut r = agent.get(url);
    if let Some((at, len)) = range {
        r = r.header("Range", format!("bytes={at}-{}", at + len - 1));
    }
    let mut a = r.call().map_err(later)?;
    match (a.status().as_u16(), range) {
        (200, None) | (206, Some(_)) => (),
        (200, Some(_)) => return Err(NetError::Never("the server ignores range requests".into())),
        (s @ (408 | 425 | 429 | 500..=599), _) => return Err(NetError::Later(format!("status {s}"))),
        (s, _) => return Err(NetError::Never(format!("status {s}"))),
    }
    let data = a.body_mut().with_config().limit(max + 1).read_to_vec().map_err(later)?;
    if data.len() as u64 > max {
        return Err(NetError::Never("larger than announced".into()));
    }
    match range {
        Some((_, len)) if data.len() as u64 != len => Err(NetError::Later("cut short".into())),
        _ => Ok(data),
    }
}

impl Net for NativeNet {
    type Bytes = Vec<u8>;

    async fn fetch(&self, url: &str, range: Option<(u64, u64)>, max: u64) -> Result<Vec<u8>, NetError> {
        type Slot = (Option<Result<Vec<u8>, NetError>>, Option<Waker>);
        let slot: Arc<Mutex<Slot>> = Arc::default();
        let (agent, url, theirs) = (self.0.clone(), url.to_string(), slot.clone());
        std::thread::spawn(move || {
            let r = get(&agent, &url, range, max);
            let mut s = theirs.lock().expect("slot");
            s.0 = Some(r);
            if let Some(w) = s.1.take() {
                w.wake();
            }
        });
        std::future::poll_fn(|cx| {
            let mut s = slot.lock().expect("slot");
            match s.0.take() {
                Some(r) => Poll::Ready(r),
                None => {
                    s.1 = Some(cx.waker().clone());
                    Poll::Pending
                }
            }
        })
        .await
    }

    async fn sha256(&self, data: &Vec<u8>) -> [u8; 32] {
        Sha256::digest(data).into()
    }

    fn len(&self, data: &Vec<u8>) -> u64 {
        data.len() as u64
    }

    fn to_vec(&self, data: &Vec<u8>) -> Vec<u8> {
        data.clone()
    }
}
