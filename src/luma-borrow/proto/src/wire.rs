// SPDX-License-Identifier: Apache-2.0
//! Values on the wire: little endian, every length bounded by its type.

use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    /// The body ends inside a value.
    Short,
    /// A length is above the limit of its field.
    TooLong { limit: usize, got: usize },
    /// A value outside its range (an enum, a boolean, a scale, text that is not UTF-8).
    Invalid(&'static str),
    /// A message type this version must understand and does not.
    Unknown(u16),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Short => write!(f, "message ends early"),
            Error::TooLong { limit, got } => write!(f, "length {got} above {limit}"),
            Error::Invalid(what) => write!(f, "invalid {what}"),
            Error::Unknown(t) => write!(f, "unknown message {t:#06x}"),
        }
    }
}
impl std::error::Error for Error {}

pub struct Reader<'a>(pub &'a [u8]);

impl<'a> Reader<'a> {
    pub fn take(&mut self, n: usize) -> Result<&'a [u8], Error> {
        if self.0.len() < n {
            return Err(Error::Short);
        }
        let (a, b) = self.0.split_at(n);
        self.0 = b;
        Ok(a)
    }
}

pub trait Wire: Sized {
    fn put(&self, out: &mut Vec<u8>);
    fn get(r: &mut Reader) -> Result<Self, Error>;
}

macro_rules! ints { ($($t:ty)*) => { $(
    impl Wire for $t {
        fn put(&self, out: &mut Vec<u8>) { out.extend_from_slice(&self.to_le_bytes()) }
        fn get(r: &mut Reader) -> Result<Self, Error> {
            Ok(<$t>::from_le_bytes(r.take(std::mem::size_of::<$t>())?.try_into().unwrap()))
        }
    }
)* } }
ints!(u8 u16 u32 u64 i16 i32 i64);

impl Wire for bool {
    fn put(&self, out: &mut Vec<u8>) {
        out.push(*self as u8)
    }
    fn get(r: &mut Reader) -> Result<Self, Error> {
        match u8::get(r)? {
            0 => Ok(false),
            1 => Ok(true),
            _ => Err(Error::Invalid("boolean")),
        }
    }
}

impl<const N: usize> Wire for [u8; N] {
    fn put(&self, out: &mut Vec<u8>) {
        out.extend_from_slice(self)
    }
    fn get(r: &mut Reader) -> Result<Self, Error> {
        Ok(r.take(N)?.try_into().unwrap())
    }
}

fn get_len(r: &mut Reader, limit: usize) -> Result<usize, Error> {
    let got = u32::get(r)? as usize;
    if got > limit {
        return Err(Error::TooLong { limit, got });
    }
    Ok(got)
}

/// UTF-8 of at most N bytes. Longer text is cut at a character when it is made.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Text<const N: usize>(String);

impl<const N: usize> Text<N> {
    pub fn new(s: &str) -> Self {
        let mut end = s.len().min(N);
        while !s.is_char_boundary(end) {
            end -= 1;
        }
        Text(s[..end].to_owned())
    }
    pub fn as_str(&self) -> &str {
        &self.0
    }
}
impl<const N: usize> Wire for Text<N> {
    fn put(&self, out: &mut Vec<u8>) {
        (self.0.len() as u32).put(out);
        out.extend_from_slice(self.0.as_bytes());
    }
    fn get(r: &mut Reader) -> Result<Self, Error> {
        let n = get_len(r, N)?;
        let s = std::str::from_utf8(r.take(n)?).map_err(|_| Error::Invalid("text"))?;
        if s.contains('\0') {
            return Err(Error::Invalid("text"));
        }
        Ok(Text(s.to_owned()))
    }
}

/// A password: never printed, overwritten when dropped.
#[derive(Clone, PartialEq, Eq, Default)]
pub struct Secret<const N: usize>(Text<N>);

impl<const N: usize> Secret<N> {
    pub fn new(s: &str) -> Self {
        Secret(Text::new(s))
    }
    pub fn reveal(&self) -> &str {
        self.0.as_str()
    }
}
impl<const N: usize> fmt::Debug for Secret<N> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Secret")
    }
}
impl<const N: usize> Drop for Secret<N> {
    fn drop(&mut self) {
        // SAFETY: zero bytes are valid UTF-8.
        for b in unsafe { self.0 .0.as_bytes_mut() } {
            unsafe { std::ptr::write_volatile(b, 0) };
        }
    }
}
impl<const N: usize> Wire for Secret<N> {
    fn put(&self, out: &mut Vec<u8>) {
        self.0.put(out)
    }
    fn get(r: &mut Reader) -> Result<Self, Error> {
        Ok(Secret(Text::get(r)?))
    }
}

/// At most N values. The decoder never reserves more than the bytes that are there.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct List<T, const N: usize>(Vec<T>);

impl<T, const N: usize> List<T, N> {
    pub fn new(v: Vec<T>) -> Result<Self, Error> {
        if v.len() > N {
            return Err(Error::TooLong { limit: N, got: v.len() });
        }
        Ok(List(v))
    }
    pub fn as_slice(&self) -> &[T] {
        &self.0
    }
}
impl<T: Wire, const N: usize> Wire for List<T, N> {
    fn put(&self, out: &mut Vec<u8>) {
        (self.0.len() as u32).put(out);
        self.0.iter().for_each(|v| v.put(out));
    }
    fn get(r: &mut Reader) -> Result<Self, Error> {
        let n = get_len(r, N)?;
        let mut v = Vec::with_capacity(n.min(r.0.len()));
        for _ in 0..n {
            v.push(T::get(r)?);
        }
        Ok(List(v))
    }
}

/// Declares enums with a fixed number for each value.
#[macro_export]
macro_rules! wire_enum { ($($(#[$m:meta])* $n:ident { $($(#[$vm:meta])* $v:ident = $x:expr),* $(,)? })*) => { $(
    $(#[$m])*
    #[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
    #[repr(u8)]
    pub enum $n { #[default] $($(#[$vm])* $v = $x),* }
    impl $crate::Wire for $n {
        fn put(&self, out: &mut Vec<u8>) { out.push(*self as u8) }
        fn get(r: &mut $crate::Reader) -> Result<Self, $crate::Error> {
            match u8::get(r)? { $($x => Ok($n::$v),)* _ => Err($crate::Error::Invalid(stringify!($n))) }
        }
    }
)* } }

/// Declares structs. Fields may be added at the end only: an older reader ignores them, a newer
/// one takes the default when they are missing. That holds for messages, not for nested structs.
#[macro_export]
macro_rules! wire_struct { ($($(#[$m:meta])* $n:ident { $($(#[$fm:meta])* $f:ident: $t:ty),* $(,)? })*) => { $(
    $(#[$m])*
    #[derive(Debug, Clone, PartialEq, Eq, Default)]
    pub struct $n { $($(#[$fm])* pub $f: $t),* }
    impl $crate::Wire for $n {
        #[allow(unused_variables)]
        fn put(&self, out: &mut Vec<u8>) { $(self.$f.put(out);)* }
        #[allow(unused_variables)]
        fn get(r: &mut $crate::Reader) -> Result<Self, $crate::Error> { Ok($n { $($f: <$t>::get(r)?),* }) }
    }
)* } }

/// Declares the messages of one lane as an enum over structs.
#[macro_export]
macro_rules! wire_messages { ($(#[$m:meta])* $n:ident { $($id:literal => $v:ident),* $(,)? }) => {
    $(#[$m])*
    #[derive(Debug, Clone, PartialEq, Eq)]
    pub enum $n { $($v($v)),*, /// Optional and not known here: skip it.
        Skipped(u16) }
    impl $n {
        pub fn id(&self) -> u16 { match self { $($n::$v(_) => $id),*, $n::Skipped(t) => *t } }
        /// The body only.
        pub fn body(&self) -> Vec<u8> {
            let mut out = Vec::new();
            match self { $($n::$v(m) => $crate::Wire::put(m, &mut out)),*, $n::Skipped(_) => {} }
            out
        }
        pub fn parse(id: u16, body: &[u8]) -> Result<Self, $crate::Error> {
            let mut r = $crate::Reader(body);
            match id {
                $($id => Ok($n::$v(<$v as $crate::Wire>::get(&mut r)?)),)*
                t if t & $crate::OPTIONAL != 0 => Ok($n::Skipped(t)),
                t => Err($crate::Error::Unknown(t)),
            }
        }
    }
} }
