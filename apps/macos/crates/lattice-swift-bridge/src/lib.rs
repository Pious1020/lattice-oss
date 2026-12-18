//! Narrow, versioned C ABI for Lattice's native SwiftUI macOS shell.
//!
//! The bridge owns no UI layout. It adapts the real `lattice-core` runtime and
//! the real `lattice-viewport` Metal view while making ownership, correlation,
//! thread affinity, and shutdown behavior explicit at the C boundary.

#![deny(unsafe_op_in_unsafe_fn)]

mod abi;
mod protocol;
mod runtime;
mod strings;
mod viewport;

pub use abi::*;
