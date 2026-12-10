// SPDX-License-Identifier: Apache-2.0
//! TEE backends. Each takes one serialized `PerformOpReq` and returns one
//! complete serialized `PerformOpRsp`.

use std::io;

pub mod trusty;

pub trait Backend: Send {
    fn execute(&mut self, req: &[u8]) -> io::Result<Vec<u8>>;
    fn describe(&self) -> String;
}

/// `trusty:/dev/trusty-ipc-dev0`, `qtee`, `mtk`.
pub fn open(spec: &str) -> io::Result<Box<dyn Backend>> {
    let (kind, arg) = spec.split_once(':').unwrap_or((spec, ""));
    match kind {
        "trusty" => {
            let dev = if arg.is_empty() { trusty::DEFAULT_DEVICE } else { arg };
            Ok(Box::new(trusty::Trusty::connect(dev, trusty::KEYMINT_PORT)?))
        }
        // FP6: Qualcomm's KeyMint TA speaks a proprietary protocol to Qualcomm's
        // HAL. The plan (docs/design/keymint-broker.md) runs that HAL over the
        // upstream QCOMTEE driver with the fp6-fingerprint-qsee-bridge transport
        // and translates kmr-wire to its AIDL calls.
        "qtee" | "mtk" => Err(io::Error::new(io::ErrorKind::Unsupported,
                                             format!("{kind} backend is not implemented yet"))),
        _ => Err(io::Error::new(io::ErrorKind::InvalidInput, format!("unknown backend {spec}"))),
    }
}
