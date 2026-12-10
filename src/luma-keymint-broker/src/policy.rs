// SPDX-License-Identifier: Apache-2.0
//! What an Android instance may ask of the device's KeyMint.
//!
//! The TEE holds one KeyMint for the whole device. Root of trust, attestation
//! IDs and the boot environment are set by the bootloader and the factory, never
//! by an instance, so those operations are refused. Destructive device-wide
//! operations are refused because the TEE is shared. Start-of-day HAL info and
//! the instance's APEX module hash (Android 16 keystore2 stops the boot without
//! it) are forwarded once per boot and answered locally afterwards, since the TEE
//! takes them only once.

use crate::wire::op;

#[derive(Debug, PartialEq, Eq)]
pub enum Decision {
    /// Pass the request to the TEE unchanged.
    Forward,
    /// Forward the first time this boot, then answer success locally if the
    /// request is byte-identical, or refuse if it differs.
    Once,
    /// Refuse with `ErrorCode::UNIMPLEMENTED`.
    Refuse(&'static str),
    /// Not a KeyMint request.
    Malformed,
}

pub fn decide(opcode: Option<u32>) -> Decision {
    match opcode {
        None => Decision::Malformed,
        Some(op::SET_BOOT_INFO) => Decision::Refuse("root of trust comes from the bootloader"),
        Some(op::SET_ATTESTATION_IDS) => Decision::Refuse("attestation IDs are provisioned at the factory"),
        Some(op::DEVICE_DESTROY_ATTESTATION_IDS) => Decision::Refuse("destroying attestation IDs is irreversible"),
        Some(op::DEVICE_DELETE_ALL_KEYS) => Decision::Refuse("the TEE is shared; delete keys one at a time"),
        Some(op::SET_HAL_INFO | op::SET_HAL_VERSION | op::DEVICE_EARLY_BOOT_ENDED
             | op::SET_ADDITIONAL_ATTESTATION_INFO) => Decision::Once,
        Some(_) => Decision::Forward,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn provisioning_is_refused() {
        for code in [op::SET_BOOT_INFO, op::SET_ATTESTATION_IDS,
                     op::DEVICE_DESTROY_ATTESTATION_IDS, op::DEVICE_DELETE_ALL_KEYS] {
            assert!(matches!(decide(Some(code)), Decision::Refuse(_)), "{code:#x}");
        }
    }

    #[test]
    fn normal_operations_pass() {
        assert_eq!(decide(Some(op::DEVICE_GET_HARDWARE_INFO)), Decision::Forward);
        assert_eq!(decide(Some(op::RPC_GET_HARDWARE_INFO)), Decision::Forward);
        assert_eq!(decide(Some(0x13)), Decision::Forward); // GenerateKey
        assert_eq!(decide(Some(op::SET_HAL_INFO)), Decision::Once);
        assert_eq!(decide(Some(op::SET_ADDITIONAL_ATTESTATION_INFO)), Decision::Once);
        assert_eq!(decide(None), Decision::Malformed);
    }
}
