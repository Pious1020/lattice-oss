//! Exact and advisory identities.
//!
//! [`Sha256`] is the only authority-bearing identity. [`Signature64`] is a
//! deterministic, reversible table index and repetition hint; equality of two
//! signatures is never sufficient for a cache hit or external claim.

use std::collections::BTreeMap;
use std::fmt;

use serde::{Deserialize, Deserializer, Serialize, Serializer, de};
use serde_json::Value;
use sha2::{Digest, Sha256 as Sha256Hasher};

const SIGNATURE_DOMAIN: &[u8] = b"contextfish.signature.v1\0";

/// A strict lowercase hexadecimal SHA-256 digest.
#[derive(Clone, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct Sha256(String);

/// Compatibility name for call sites that prefer an explicit suffix.
pub type Sha256Digest = Sha256;

impl Sha256 {
    pub const HEX_LEN: usize = 64;

    pub fn from_hex(value: impl Into<String>) -> Result<Self, IdentityError> {
        let value = value.into();
        if value.len() != Self::HEX_LEN
            || !value
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        {
            return Err(IdentityError::InvalidSha256);
        }
        Ok(Self(value))
    }

    #[must_use]
    pub fn digest_bytes(bytes: &[u8]) -> Self {
        let digest = Sha256Hasher::digest(bytes);
        Self(hex_encode(&digest))
    }

    pub fn digest_serializable<T: Serialize + ?Sized>(value: &T) -> Result<Self, IdentityError> {
        canonical_json_sha256(value)
    }

    #[must_use]
    pub fn as_hex(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for Sha256 {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.debug_tuple("Sha256").field(&self.0).finish()
    }
}

impl fmt::Display for Sha256 {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(&self.0)
    }
}

impl Serialize for Sha256 {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(self.as_hex())
    }
}

impl<'de> Deserialize<'de> for Sha256 {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let value = String::deserialize(deserializer)?;
        Self::from_hex(value).map_err(de::Error::custom)
    }
}

/// A fast, non-authoritative 64-bit signature.
#[derive(Clone, Copy, Debug, Default, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct Signature64(u64);

impl Signature64 {
    pub const ZERO: Self = Self(0);

    #[must_use]
    pub const fn new(value: u64) -> Self {
        Self(value)
    }

    #[must_use]
    pub const fn get(self) -> u64 {
        self.0
    }

    /// Derives a stable atom from a versioned domain and canonical bytes.
    #[must_use]
    pub fn atom(domain: &str, bytes: &[u8]) -> Self {
        let mut hasher = Sha256Hasher::new();
        hasher.update(SIGNATURE_DOMAIN);
        hasher.update((domain.len() as u64).to_be_bytes());
        hasher.update(domain.as_bytes());
        hasher.update((bytes.len() as u64).to_be_bytes());
        hasher.update(bytes);
        let digest = hasher.finalize();
        Self(u64::from_be_bytes([
            digest[0], digest[1], digest[2], digest[3], digest[4], digest[5], digest[6], digest[7],
        ]))
    }

    #[must_use]
    pub const fn toggled(self, atom: Self) -> Self {
        Self(self.0 ^ atom.0)
    }

    pub fn toggle(&mut self, atom: Self) {
        self.0 ^= atom.0;
    }
}

impl fmt::Display for Signature64 {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{:016x}", self.0)
    }
}

impl Serialize for Signature64 {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(&format!("{:016x}", self.0))
    }
}

impl<'de> Deserialize<'de> for Signature64 {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let value = String::deserialize(deserializer)?;
        if value.len() != 16
            || !value
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
        {
            return Err(de::Error::custom(
                "expected 16 lowercase hexadecimal digits",
            ));
        }
        u64::from_str_radix(&value, 16)
            .map(Self)
            .map_err(de::Error::custom)
    }
}

/// The two unequal position identities plus an explicit provenance binding.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PositionIdentity {
    pub signature: Signature64,
    pub position_sha256: Sha256,
    pub provenance_sha256: Sha256,
}

/// A reversible XOR delta for an incrementally maintained signature.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub struct SignatureDelta(Signature64);

impl SignatureDelta {
    #[must_use]
    pub const fn empty() -> Self {
        Self(Signature64::ZERO)
    }

    pub fn toggle(&mut self, atom: Signature64) {
        self.0.toggle(atom);
    }

    pub fn replace(&mut self, old: Signature64, new: Signature64) {
        self.toggle(old);
        self.toggle(new);
    }

    #[must_use]
    pub const fn apply(self, signature: Signature64) -> Signature64 {
        signature.toggled(self.0)
    }
}

/// Serializes a value using ContextFish's integer-only canonical JSON profile.
///
/// Object keys are UTF-8 lexicographically sorted, arrays retain order, strings
/// use `serde_json` escaping, and floating-point values are rejected. The
/// profile intentionally avoids platform- or language-dependent NaN and float
/// representations.
pub fn canonical_json_bytes<T: Serialize + ?Sized>(value: &T) -> Result<Vec<u8>, IdentityError> {
    let value = serde_json::to_value(value).map_err(IdentityError::Serialize)?;
    let mut output = Vec::new();
    write_canonical(&value, &mut output)?;
    Ok(output)
}

pub fn canonical_json_sha256<T: Serialize + ?Sized>(value: &T) -> Result<Sha256, IdentityError> {
    Ok(Sha256::digest_bytes(&canonical_json_bytes(value)?))
}

fn write_canonical(value: &Value, output: &mut Vec<u8>) -> Result<(), IdentityError> {
    match value {
        Value::Null => output.extend_from_slice(b"null"),
        Value::Bool(true) => output.extend_from_slice(b"true"),
        Value::Bool(false) => output.extend_from_slice(b"false"),
        Value::Number(number) => {
            if number.is_f64() {
                return Err(IdentityError::FloatingPoint);
            }
            output.extend_from_slice(number.to_string().as_bytes());
        }
        Value::String(string) => {
            serde_json::to_writer(output, string).map_err(IdentityError::Serialize)?;
        }
        Value::Array(values) => {
            output.push(b'[');
            for (index, item) in values.iter().enumerate() {
                if index != 0 {
                    output.push(b',');
                }
                write_canonical(item, output)?;
            }
            output.push(b']');
        }
        Value::Object(values) => {
            output.push(b'{');
            let sorted = values.iter().collect::<BTreeMap<_, _>>();
            for (index, (key, item)) in sorted.into_iter().enumerate() {
                if index != 0 {
                    output.push(b',');
                }
                serde_json::to_writer(&mut *output, key).map_err(IdentityError::Serialize)?;
                output.push(b':');
                write_canonical(item, output)?;
            }
            output.push(b'}');
        }
    }
    Ok(())
}

fn hex_encode(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut output = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        output.push(char::from(HEX[usize::from(byte >> 4)]));
        output.push(char::from(HEX[usize::from(byte & 0x0f)]));
    }
    output
}

#[derive(Debug)]
pub enum IdentityError {
    InvalidSha256,
    DigestMismatch,
    FloatingPoint,
    Serialize(serde_json::Error),
}

impl fmt::Display for IdentityError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidSha256 => formatter.write_str("expected 64 lowercase hexadecimal digits"),
            Self::DigestMismatch => formatter.write_str("exact digest does not match content"),
            Self::FloatingPoint => {
                formatter.write_str("floating-point values are not canonical ContextFish input")
            }
            Self::Serialize(error) => write!(formatter, "cannot canonicalize identity: {error}"),
        }
    }
}

impl std::error::Error for IdentityError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Serialize(error) => Some(error),
            Self::InvalidSha256 | Self::DigestMismatch | Self::FloatingPoint => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;

    use serde_json::json;

    use super::*;

    #[test]
    fn canonical_hash_sorts_object_keys() {
        let mut first = HashMap::new();
        first.insert("z", 2_u64);
        first.insert("a", 1_u64);
        let expected = Sha256::digest_bytes(br#"{"a":1,"z":2}"#);
        assert!(matches!(
            Sha256::digest_serializable(&first),
            Ok(actual) if actual == expected
        ));
    }

    #[test]
    fn canonical_profile_rejects_float_even_when_finite() {
        assert!(matches!(
            canonical_json_bytes(&json!({"weight": 0.5})),
            Err(IdentityError::FloatingPoint)
        ));
    }

    #[test]
    fn signature_delta_is_its_own_inverse() {
        let start = Signature64::new(0x1234);
        let atom = Signature64::atom("piece", b"p-1@a1");
        let mut delta = SignatureDelta::empty();
        delta.toggle(atom);
        assert_eq!(delta.apply(delta.apply(start)), start);
    }

    #[test]
    fn digest_deserialization_is_strict_lowercase() {
        let upper = format!("\"{}\"", "A".repeat(64));
        assert!(serde_json::from_str::<Sha256>(&upper).is_err());
        let lower = format!("\"{}\"", "a".repeat(64));
        assert!(serde_json::from_str::<Sha256>(&lower).is_ok());
    }
}
