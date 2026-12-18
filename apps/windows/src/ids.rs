use std::fmt;

use serde::{Deserialize, Serialize};
use uuid::Uuid;

macro_rules! id_type {
    ($name:ident, $prefix:literal) => {
        #[derive(Clone, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
        #[serde(transparent)]
        pub struct $name(String);

        impl $name {
            pub fn new() -> Self {
                Self(format!("{}{}", $prefix, Uuid::new_v4()))
            }

            pub fn parse(value: impl Into<String>) -> Result<Self, IdError> {
                let value = value.into();
                if value.starts_with($prefix)
                    && value.len() <= 160
                    && value.chars().all(|character| {
                        character.is_ascii_alphanumeric() || matches!(character, '-' | '_')
                    })
                {
                    Ok(Self(value))
                } else {
                    Err(IdError::Invalid {
                        kind: stringify!($name),
                    })
                }
            }

            pub fn as_str(&self) -> &str {
                &self.0
            }
        }

        impl Default for $name {
            fn default() -> Self {
                Self::new()
            }
        }

        impl fmt::Display for $name {
            fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str(&self.0)
            }
        }
    };
}

#[derive(Clone, Debug, Eq, PartialEq, thiserror::Error)]
pub enum IdError {
    #[error("invalid {kind} identity")]
    Invalid { kind: &'static str },
}

id_type!(WorkspaceId, "ws-");
id_type!(ProjectId, "prj-");
id_type!(RequestId, "req-");
id_type!(SubmissionId, "sub-");
id_type!(ConversationId, "con-");
id_type!(TurnId, "turn-");
id_type!(TransferId, "xfer-");

#[derive(
    Clone, Copy, Debug, Default, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize,
)]
#[serde(transparent)]
pub struct SelectionGeneration(u64);

impl SelectionGeneration {
    pub const fn value(self) -> u64 {
        self.0
    }

    pub fn advance(&mut self) -> Self {
        self.0 = self.0.saturating_add(1);
        *self
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identities_are_distinct_and_validated() {
        let workspace = WorkspaceId::new();
        let request = RequestId::new();
        assert!(workspace.as_str().starts_with("ws-"));
        assert!(request.as_str().starts_with("req-"));
        assert!(WorkspaceId::parse(request.to_string()).is_err());
        assert!(WorkspaceId::parse("ws-has spaces").is_err());
    }

    #[test]
    fn selection_generation_saturates() {
        let mut generation = SelectionGeneration(u64::MAX);
        assert_eq!(generation.advance().value(), u64::MAX);
    }
}
