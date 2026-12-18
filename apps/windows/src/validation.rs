use std::path::{Path, PathBuf};

use url::{Host, Url};

pub const DEFAULT_API_BASE_URL: &str = "http://127.0.0.1:8000";
pub const MAX_PROJECT_BYTES: u64 = 8 * 1024 * 1024;
pub const MAX_LOCAL_STL_BYTES: u64 = 256 * 1024 * 1024;
pub const MAX_LOCAL_STL_BATCH_BYTES: u64 = 512 * 1024 * 1024;
pub const MAX_ATTACHMENTS: usize = 8;
pub const MAX_ATTACHMENT_BYTES: u64 = 5 * 1024 * 1024;
pub const MAX_ATTACHMENT_BATCH_BYTES: u64 = 20 * 1024 * 1024;
pub const MAX_ASSISTANT_ARTIFACT_BYTES: u64 = 64 * 1024 * 1024;
pub const MAX_TRANSCRIPT_MESSAGES: usize = 2_000;
pub const MAX_ASSISTANT_ARTIFACTS: usize = 128;
pub const MAX_ACTIVITY_ITEMS: usize = 512;
pub const MAX_PROJECT_RUNS: usize = 10_000;
pub const MAX_RECENT_PROJECTS: usize = 32;
pub const MAX_ERROR_CHARS: usize = 1_024;
pub const MAX_BASE_URL_CHARS: usize = 2_048;
pub const MAX_PROMPT_CHARS: usize = 32_000;
pub const MAX_EDIT_TARGET_CHARS: usize = 256;
pub const MAX_EDIT_STRING_CHARS: usize = 4_096;

#[derive(Clone, Debug, Eq, PartialEq, thiserror::Error)]
pub enum ValidationError {
    #[error("server address must be a valid HTTP or HTTPS URL")]
    InvalidUrl,
    #[error("server address cannot contain credentials, a query, or a fragment")]
    UnsafeUrl,
    #[error("unencrypted HTTP is allowed only for a literal loopback address")]
    NonLoopbackHttp,
    #[error("server address must not contain a path")]
    UrlPath,
    #[error("{kind} is empty")]
    Empty { kind: &'static str },
    #[error("{kind} exceeds the {limit} byte limit")]
    TooLarge { kind: &'static str, limit: u64 },
    #[error("unsupported attachment type")]
    UnsupportedAttachment,
    #[error("path must name a file")]
    NotAFile,
}

pub fn validate_base_url(value: &str) -> Result<Url, ValidationError> {
    if value.trim().len() > MAX_BASE_URL_CHARS {
        return Err(ValidationError::InvalidUrl);
    }
    let parsed = Url::parse(value.trim()).map_err(|_| ValidationError::InvalidUrl)?;
    if !matches!(parsed.scheme(), "http" | "https") || parsed.host_str().is_none() {
        return Err(ValidationError::InvalidUrl);
    }
    if !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed.query().is_some()
        || parsed.fragment().is_some()
    {
        return Err(ValidationError::UnsafeUrl);
    }
    if parsed.path() != "/" && !parsed.path().is_empty() {
        return Err(ValidationError::UrlPath);
    }
    if parsed.scheme() == "http" {
        let loopback = match parsed.host().ok_or(ValidationError::InvalidUrl)? {
            Host::Domain(host) => host.eq_ignore_ascii_case("localhost"),
            Host::Ipv4(address) => address.is_loopback(),
            Host::Ipv6(address) => address.is_loopback(),
        };
        if !loopback {
            return Err(ValidationError::NonLoopbackHttp);
        }
    }
    Ok(parsed)
}

pub fn is_public_https_url(value: &str) -> bool {
    let Ok(url) = Url::parse(value) else {
        return false;
    };
    if url.scheme() != "https"
        || !url.username().is_empty()
        || url.password().is_some()
        || url.host().is_none()
    {
        return false;
    }
    match url.host() {
        Some(Host::Domain(domain)) => {
            let domain = domain.trim_end_matches('.').to_ascii_lowercase();
            domain.contains('.')
                && domain != "localhost"
                && !domain.ends_with(".localhost")
                && !domain.ends_with(".local")
                && !domain.ends_with(".internal")
        }
        Some(Host::Ipv4(address)) => {
            let octets = address.octets();
            !address.is_private()
                && !address.is_loopback()
                && !address.is_link_local()
                && !address.is_broadcast()
                && !address.is_unspecified()
                && !address.is_multicast()
                && !(octets[0] == 100 && (64..=127).contains(&octets[1]))
        }
        Some(Host::Ipv6(address)) => {
            !address.is_loopback()
                && !address.is_unspecified()
                && !address.is_unique_local()
                && !address.is_unicast_link_local()
                && !address.is_multicast()
        }
        None => false,
    }
}

pub fn validate_file_size(
    kind: &'static str,
    size: u64,
    limit: u64,
) -> Result<(), ValidationError> {
    if size == 0 {
        return Err(ValidationError::Empty { kind });
    }
    if size > limit {
        return Err(ValidationError::TooLarge { kind, limit });
    }
    Ok(())
}

pub fn attachment_kind(path: &Path) -> Result<&'static str, ValidationError> {
    let extension = path
        .extension()
        .and_then(|value| value.to_str())
        .map(str::to_ascii_lowercase)
        .ok_or(ValidationError::UnsupportedAttachment)?;
    match extension.as_str() {
        "stl" | "step" | "stp" => Ok("cad"),
        "png" | "jpg" | "jpeg" | "webp" => Ok("image"),
        "pdf" | "txt" | "md" | "csv" | "json" => Ok("document"),
        "latticeproject" | "latticewin" => Ok("project"),
        _ => Err(ValidationError::UnsupportedAttachment),
    }
}

pub fn display_filename(path: &Path) -> Result<String, ValidationError> {
    path.file_name()
        .and_then(|value| value.to_str())
        .filter(|value| !value.is_empty() && value.len() <= 255)
        .map(ToOwned::to_owned)
        .ok_or(ValidationError::NotAFile)
}

pub fn sanitized_error(error: impl std::fmt::Display) -> String {
    let source = error.to_string();
    let mut sanitized = String::with_capacity(source.len().min(MAX_ERROR_CHARS));
    for character in source.chars().take(MAX_ERROR_CHARS) {
        if character.is_control() && !matches!(character, '\n' | '\t') {
            sanitized.push(' ');
        } else {
            sanitized.push(character);
        }
    }
    sanitized
}

pub fn normalized_path(path: PathBuf) -> Result<PathBuf, ValidationError> {
    if path.file_name().is_none() {
        return Err(ValidationError::NotAFile);
    }
    Ok(path)
}

pub fn is_lower_sha256(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || matches!(byte, b'a'..=b'f'))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn url_policy_accepts_only_loopback_http_or_https() {
        assert!(validate_base_url(DEFAULT_API_BASE_URL).is_ok());
        assert!(validate_base_url("http://[::1]:8000").is_ok());
        assert!(validate_base_url("https://studio.example.test").is_ok());
        assert_eq!(
            validate_base_url("http://example.test"),
            Err(ValidationError::NonLoopbackHttp)
        );
        assert_eq!(
            validate_base_url("https://user:secret@example.test"),
            Err(ValidationError::UnsafeUrl)
        );
        assert_eq!(
            validate_base_url("https://example.test/api"),
            Err(ValidationError::UrlPath)
        );
    }

    #[test]
    fn attachment_policy_is_explicit() {
        assert_eq!(attachment_kind(Path::new("part.step")), Ok("cad"));
        assert_eq!(attachment_kind(Path::new("notes.md")), Ok("document"));
        assert_eq!(
            attachment_kind(Path::new("payload.exe")),
            Err(ValidationError::UnsupportedAttachment)
        );
    }

    #[test]
    fn citation_policy_rejects_private_and_credentialed_urls() {
        assert!(is_public_https_url("https://example.com/evidence"));
        assert!(!is_public_https_url("http://example.com/evidence"));
        assert!(!is_public_https_url("https://localhost/evidence"));
        assert!(!is_public_https_url("https://127.0.0.1/evidence"));
        assert!(!is_public_https_url(
            "https://user:secret@example.com/evidence"
        ));
    }

    #[test]
    fn errors_are_bounded_and_strip_controls() {
        let source = format!("token\u{0}{}", "x".repeat(MAX_ERROR_CHARS + 20));
        let result = sanitized_error(source);
        assert!(!result.contains('\u{0}'));
        assert_eq!(result.chars().count(), MAX_ERROR_CHARS);
    }
}
