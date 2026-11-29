//! Integer-keyed CBOR maps and arrays as OSP uses them.

use ciborium::value::{Integer, Value};

use crate::Error;

#[derive(Default)]
pub struct MapBuilder(Vec<(Value, Value)>);

impl MapBuilder {
    pub fn new() -> Self {
        Self(Vec::new())
    }
    pub fn put(mut self, k: u64, v: impl Into<Value>) -> Self {
        self.0.push((Value::Integer(k.into()), v.into()));
        self
    }
    pub fn opt(self, k: u64, v: Option<impl Into<Value>>) -> Self {
        match v {
            Some(v) => self.put(k, v),
            None => self,
        }
    }
    pub fn build(self) -> Value {
        Value::Map(self.0)
    }
}

pub fn uint(v: u64) -> Value {
    Value::Integer(v.into())
}
pub fn int(v: i64) -> Value {
    Value::Integer(v.into())
}
pub fn bytes(v: &[u8]) -> Value {
    Value::Bytes(v.to_vec())
}
pub fn text(v: &str) -> Value {
    Value::Text(v.to_owned())
}
pub fn array(v: impl IntoIterator<Item = Value>) -> Value {
    Value::Array(v.into_iter().collect())
}

/// A decoded integer-keyed map with typed getters.
pub struct Map<'a>(&'a [(Value, Value)]);

impl<'a> Map<'a> {
    pub fn from(v: &'a Value) -> Result<Self, Error> {
        match v {
            Value::Map(m) => Ok(Self(m)),
            _ => Err(Error::Schema("expected a map")),
        }
    }
    pub fn get(&self, key: u64) -> Option<&'a Value> {
        self.0.iter().find_map(|(k, v)| match k {
            Value::Integer(i) if u64::try_from(*i).ok() == Some(key) => Some(v),
            _ => None,
        })
    }
    pub fn req(&self, key: u64) -> Result<&'a Value, Error> {
        self.get(key).ok_or(Error::Missing(key))
    }
    pub fn uint(&self, key: u64) -> Result<u64, Error> {
        as_uint(self.req(key)?)
    }
    pub fn opt_uint(&self, key: u64) -> Result<Option<u64>, Error> {
        self.get(key).map(as_uint).transpose()
    }
    pub fn int(&self, key: u64) -> Result<i64, Error> {
        as_int(self.req(key)?)
    }
    pub fn opt_int(&self, key: u64) -> Result<Option<i64>, Error> {
        self.get(key).map(as_int).transpose()
    }
    pub fn text(&self, key: u64) -> Result<String, Error> {
        as_text(self.req(key)?)
    }
    pub fn opt_text(&self, key: u64) -> Result<Option<String>, Error> {
        self.get(key).map(as_text).transpose()
    }
    pub fn bytes(&self, key: u64) -> Result<Vec<u8>, Error> {
        as_bytes(self.req(key)?)
    }
    pub fn opt_bool(&self, key: u64) -> Result<Option<bool>, Error> {
        self.get(key).map(as_bool).transpose()
    }
    pub fn opt_f64(&self, key: u64) -> Result<Option<f64>, Error> {
        self.get(key).map(as_f64).transpose()
    }
    pub fn array(&self, key: u64) -> Result<&'a [Value], Error> {
        as_array(self.req(key)?)
    }
    pub fn opt_array(&self, key: u64) -> Result<&'a [Value], Error> {
        match self.get(key) {
            Some(v) => as_array(v),
            None => Ok(&[]),
        }
    }
}

pub fn as_uint(v: &Value) -> Result<u64, Error> {
    match v {
        Value::Integer(i) => u64::try_from(*i).map_err(|_| Error::Schema("expected uint")),
        _ => Err(Error::Schema("expected uint")),
    }
}
pub fn as_int(v: &Value) -> Result<i64, Error> {
    match v {
        Value::Integer(i) => i64::try_from(*i).map_err(|_| Error::Schema("expected int")),
        _ => Err(Error::Schema("expected int")),
    }
}
pub fn as_text(v: &Value) -> Result<String, Error> {
    match v {
        Value::Text(t) => Ok(t.clone()),
        _ => Err(Error::Schema("expected text")),
    }
}
pub fn as_bytes(v: &Value) -> Result<Vec<u8>, Error> {
    match v {
        Value::Bytes(b) => Ok(b.clone()),
        _ => Err(Error::Schema("expected bytes")),
    }
}
pub fn as_bool(v: &Value) -> Result<bool, Error> {
    match v {
        Value::Bool(b) => Ok(*b),
        _ => Err(Error::Schema("expected bool")),
    }
}
pub fn as_f64(v: &Value) -> Result<f64, Error> {
    match v {
        Value::Float(f) => Ok(*f),
        Value::Integer(i) => Ok(i128::from(*i) as f64),
        _ => Err(Error::Schema("expected float")),
    }
}
pub fn as_array(v: &Value) -> Result<&[Value], Error> {
    match v {
        Value::Array(a) => Ok(a),
        _ => Err(Error::Schema("expected array")),
    }
}

pub fn integer_value(i: Integer) -> Value {
    Value::Integer(i)
}

/// A text-keyed CBOR map of unsigned integers (luma-nearbyd's local stats
/// packets); other entries are skipped.
pub fn text_uint_map(buf: &[u8]) -> Result<Vec<(String, u64)>, Error> {
    let v: Value = ciborium::from_reader(buf).map_err(|_| Error::Schema("bad CBOR"))?;
    let Value::Map(m) = v else { return Err(Error::Schema("not a map")) };
    Ok(m.into_iter()
        .filter_map(|(k, v)| match (k, v) {
            (Value::Text(k), Value::Integer(i)) => u64::try_from(i128::from(i)).ok().map(|n| (k, n)),
            _ => None,
        })
        .collect())
}
