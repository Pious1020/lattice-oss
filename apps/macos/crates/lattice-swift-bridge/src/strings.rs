use std::ffi::{CStr, CString, c_char};

pub(crate) const MAX_COMMAND_JSON_BYTES: usize = 1024 * 1024;
pub(crate) const MAX_BASE_URL_BYTES: usize = 2 * 1024;
pub(crate) const MAX_DISPLAY_NAME_BYTES: usize = 255;

/// Read a required borrowed UTF-8 C string for the duration of one FFI call.
///
/// # Safety
///
/// A non-null `value` must point to a readable NUL-terminated C string.
pub(crate) unsafe fn required_utf8<'a>(
    value: *const c_char,
    label: &str,
) -> Result<&'a str, String> {
    if value.is_null() {
        return Err(format!("{label} must not be null"));
    }
    // SAFETY: The caller contract requires a readable NUL-terminated string;
    // the null case was rejected above.
    let value = unsafe { CStr::from_ptr(value) };
    value
        .to_str()
        .map_err(|_| format!("{label} must contain valid UTF-8"))
}

/// Read a required UTF-8 C string and reject values too large to retain before cloning them.
///
/// # Safety
///
/// A non-null `value` must point to a readable NUL-terminated C string.
pub(crate) unsafe fn required_utf8_bounded<'a>(
    value: *const c_char,
    label: &str,
    maximum_bytes: usize,
) -> Result<&'a str, String> {
    // SAFETY: The caller forwards the same readable NUL-terminated C-string contract.
    let value = unsafe { required_utf8(value, label)? };
    if value.len() > maximum_bytes {
        return Err(format!(
            "{label} exceeds the {maximum_bytes}-byte UTF-8 limit"
        ));
    }
    Ok(value)
}

pub(crate) fn owned_c_string(value: impl AsRef<str>) -> *mut c_char {
    let value = value.as_ref().replace('\0', "�");
    CString::new(value)
        .expect("embedded NUL bytes were replaced")
        .into_raw()
}

/// Set an optional C error out-parameter to null before performing work.
///
/// # Safety
///
/// A non-null `error_out` must point to writable storage for one `char *`.
pub(crate) unsafe fn clear_error(error_out: *mut *mut c_char) {
    if let Some(error_out) = unsafe { error_out.as_mut() } {
        *error_out = std::ptr::null_mut();
    }
}

/// Store one Rust-owned error allocation in an optional C out-parameter.
///
/// # Safety
///
/// A non-null `error_out` must point to writable storage for one `char *`.
pub(crate) unsafe fn set_error(error_out: *mut *mut c_char, message: impl AsRef<str>) {
    if let Some(error_out) = unsafe { error_out.as_mut() } {
        *error_out = owned_c_string(message);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_null_and_utf8_inputs() {
        // SAFETY: Null is intentionally supplied to verify validation.
        assert_eq!(
            unsafe { required_utf8(std::ptr::null(), "value") },
            Err("value must not be null".into())
        );

        let invalid = [0xff_u8, 0];
        // SAFETY: `invalid` is a readable NUL-terminated byte string.
        assert_eq!(
            unsafe { required_utf8(invalid.as_ptr().cast(), "value") },
            Err("value must contain valid UTF-8".into())
        );

        let valid = c"hello";
        // SAFETY: `valid` is a readable NUL-terminated C string.
        assert_eq!(
            unsafe { required_utf8(valid.as_ptr(), "value") }.unwrap(),
            "hello"
        );
    }

    #[test]
    fn validates_retained_string_bounds_before_cloning() {
        let maximum = 8;
        let accepted = CString::new("12345678").unwrap();
        let rejected = CString::new("123456789").unwrap();

        // SAFETY: Both values are readable NUL-terminated strings for the duration of the calls.
        assert_eq!(
            unsafe { required_utf8_bounded(accepted.as_ptr(), "value", maximum) }.unwrap(),
            "12345678"
        );
        assert_eq!(
            unsafe { required_utf8_bounded(rejected.as_ptr(), "value", maximum) },
            Err("value exceeds the 8-byte UTF-8 limit".into())
        );
    }

    #[test]
    fn owned_strings_round_trip_and_replace_interior_nul() {
        let raw = owned_c_string("before\0after");
        // SAFETY: `raw` came from `CString::into_raw` above and is reclaimed once.
        let value = unsafe { CString::from_raw(raw) };
        assert_eq!(value.to_str().unwrap(), "before�after");
    }
}
