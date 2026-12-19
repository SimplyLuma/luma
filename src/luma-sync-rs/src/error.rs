// SPDX-License-Identifier: Apache-2.0
//! Typed errors, mapped from the portal's `org.projectluma.portal.Sync.Error.*` names.

use std::fmt;

/// The D-Bus error prefix of the Sync portal.
pub const ERROR_PREFIX: &str = "org.projectluma.portal.Sync.Error.";

/// What kind of refusal or failure a call met.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
#[non_exhaustive]
pub enum ErrorKind {
    /// A malformed argument: a zone label, a name or a version.
    Invalid,
    /// Over a size cap (a name, a value, an asset, records per call).
    TooLarge,
    /// An asset descriptor that isn't a sealed memfd or a regular file outside FUSE, or that changed while copied.
    BadDescriptor,
    /// No answer in time: the client's timeout ([`crate::Client::with_timeout`]) or the service's own deadline.
    /// **A timed-out write may still have happened.** Read the record before writing it again: if it holds your
    /// value and [`crate::RecordFlags::MINE`], the write happened and its version is your next base.
    TimedOut,
    /// No such record.
    NotFound,
    /// The app's status doesn't allow it (an app whose publisher can't be verified).
    Refused,
    /// Over one of the app's quotas; [`Error::limit`] names the allowance.
    Quota,
    /// Too many calls or writes; try later. [`Error::limit`] names the limit.
    RateLimited,
    /// Another Luma account is signed in than the one whose data the app holds for the zone; nothing was written
    /// or read. Put that data aside, then fetch the zone from `""` to the end, or ask for [`crate::Store::status`].
    AccountChanged,
    /// Something else went wrong.
    Failed,
    /// An option this Luma doesn't keep yet (for example zone `classes`).
    NotSupported,
    /// There is no Sync portal on this system (another OS, an older Luma, no session bus).
    /// The app keeps its own data; nothing syncs.
    Unavailable,
}

impl ErrorKind {
    /// The kind for a portal error suffix (`"Quota"`, `"NotFound"`, …).
    pub fn from_suffix(suffix: &str) -> Option<ErrorKind> {
        Some(match suffix {
            "Invalid" => ErrorKind::Invalid,
            "TooLarge" => ErrorKind::TooLarge,
            "BadDescriptor" => ErrorKind::BadDescriptor,
            "TimedOut" => ErrorKind::TimedOut,
            "NotFound" => ErrorKind::NotFound,
            "Refused" => ErrorKind::Refused,
            "Quota" => ErrorKind::Quota,
            "RateLimited" => ErrorKind::RateLimited,
            "AccountChanged" => ErrorKind::AccountChanged,
            "Failed" => ErrorKind::Failed,
            "NotSupported" => ErrorKind::NotSupported,
            _ => return None,
        })
    }
}

/// An error from a Sync call: its kind and the service's message.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Error {
    kind: ErrorKind,
    message: String,
}

/// The bus's own ways to say that a called service didn't answer in time.
const NO_ANSWER: &[&str] = &[
    "org.freedesktop.DBus.Error.NoReply",
    "org.freedesktop.DBus.Error.Timeout",
    "org.freedesktop.DBus.Error.TimedOut",
];

/// D-Bus errors that mean "there is no Sync portal here".
const NO_PORTAL: &[&str] = &[
    "org.freedesktop.DBus.Error.ServiceUnknown",
    "org.freedesktop.DBus.Error.NameHasNoOwner",
    "org.freedesktop.DBus.Error.UnknownInterface",
    "org.freedesktop.DBus.Error.UnknownMethod",
    "org.freedesktop.DBus.Error.UnknownObject",
];

impl Error {
    /// An error of `kind` with `message`.
    pub fn new(kind: ErrorKind, message: impl Into<String>) -> Error {
        Error { kind, message: message.into() }
    }

    /// The error for "no portal on this system".
    pub fn unavailable() -> Error {
        Error::new(ErrorKind::Unavailable, "There is no Sync portal on this system.")
    }

    pub(crate) fn timed_out() -> Error {
        Error::new(ErrorKind::TimedOut, "The portal didn't answer in time; a write may still have happened.")
    }

    /// What kind of error this is.
    pub fn kind(&self) -> ErrorKind {
        self.kind
    }

    /// The service's message, as it sent it.
    pub fn message(&self) -> &str {
        &self.message
    }

    /// For [`ErrorKind::Quota`] and [`ErrorKind::RateLimited`]: the limit that was hit
    /// (`record_bytes`, `outbox_bytes`, `rate_writes`, …), from the `limit: message` form the service uses.
    pub fn limit(&self) -> Option<&str> {
        if !matches!(self.kind, ErrorKind::Quota | ErrorKind::RateLimited) {
            return None;
        }
        let (limit, _) = self.message.split_once(": ")?;
        let plain =
            !limit.is_empty() && limit.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_');
        plain.then_some(limit)
    }

    /// Maps a D-Bus error name and message to a typed error.
    pub fn from_dbus(name: &str, message: &str) -> Error {
        if NO_PORTAL.contains(&name) {
            return Error::new(ErrorKind::Unavailable, message);
        }
        if NO_ANSWER.contains(&name) {
            return Error::new(ErrorKind::TimedOut, message);
        }
        let kind = name.strip_prefix(ERROR_PREFIX).and_then(ErrorKind::from_suffix).unwrap_or(ErrorKind::Failed);
        let message = if kind == ErrorKind::Failed && !name.starts_with(ERROR_PREFIX) {
            format!("{name}: {message}")
        } else {
            message.to_owned()
        };
        Error::new(kind, message)
    }
}

impl From<zbus::Error> for Error {
    fn from(error: zbus::Error) -> Error {
        match error {
            zbus::Error::MethodError(name, detail, _) => {
                Error::from_dbus(name.as_str(), detail.as_deref().unwrap_or(""))
            }
            zbus::Error::FDO(fdo) => {
                use zbus::DBusError;
                Error::from_dbus(fdo.name().as_str(), fdo.description().unwrap_or(""))
            }
            zbus::Error::InputOutput(io) if io.kind() == std::io::ErrorKind::TimedOut => Error::timed_out(),
            zbus::Error::Address(_) | zbus::Error::InputOutput(_) | zbus::Error::Handshake(_) => {
                Error::new(ErrorKind::Unavailable, error.to_string())
            }
            other => Error::new(ErrorKind::Failed, other.to_string()),
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{:?}: {}", self.kind, self.message)
    }
}

impl std::error::Error for Error {}

/// A `Result` with [`Error`].
pub type Result<T> = std::result::Result<T, Error>;
