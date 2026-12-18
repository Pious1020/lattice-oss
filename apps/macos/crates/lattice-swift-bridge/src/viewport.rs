use std::ffi::c_void;
use std::sync::atomic::{AtomicUsize, Ordering};

use lattice_viewport::{MAX_PREPARED_MESH_EXPANDED_BYTES, PreparedMesh, prepare_stl};

#[cfg(target_os = "macos")]
use lattice_viewport::ViewportController;

pub(crate) const PREPARED_MESH_COUNT_LIMIT: usize = 16;
pub(crate) const PREPARED_MESH_BYTE_LIMIT: usize = 512 * 1024 * 1024;

static PREPARED_MESH_COUNT: AtomicUsize = AtomicUsize::new(0);
static PREPARED_MESH_BYTES: AtomicUsize = AtomicUsize::new(0);

/// Opaque CPU-only prepared-mesh allocation exposed through the C ABI.
pub struct LatticePreparedMesh {
    pub(crate) inner: PreparedMesh,
    pub(crate) _budget: PreparedMeshBudget,
}

impl LatticePreparedMesh {
    pub(crate) fn prepare(display_name: String, bytes: &[u8]) -> Result<Self, String> {
        let mut budget = PreparedMeshBudget::reserve()?;
        let inner = prepare_stl(display_name, bytes).map_err(|error| error.to_string())?;
        budget.resize(inner.expanded_byte_count())?;
        Ok(Self {
            inner,
            _budget: budget,
        })
    }
}

#[derive(Debug)]
pub(crate) struct PreparedMeshBudget {
    reserved_bytes: usize,
}

impl PreparedMeshBudget {
    fn reserve() -> Result<Self, String> {
        PREPARED_MESH_COUNT
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |current| {
                (current < PREPARED_MESH_COUNT_LIMIT).then_some(current + 1)
            })
            .map_err(|_| {
                format!(
                    "the process-wide {PREPARED_MESH_COUNT_LIMIT}-prepared-mesh limit is reached"
                )
            })?;
        let reserved_bytes = MAX_PREPARED_MESH_EXPANDED_BYTES;
        if PREPARED_MESH_BYTES
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |current| {
                current
                    .checked_add(reserved_bytes)
                    .filter(|total| *total <= PREPARED_MESH_BYTE_LIMIT)
            })
            .is_err()
        {
            PREPARED_MESH_COUNT.fetch_sub(1, Ordering::AcqRel);
            return Err(format!(
                "preparing another mesh would exceed the process-wide {PREPARED_MESH_BYTE_LIMIT}-byte expanded-mesh limit"
            ));
        }
        Ok(Self { reserved_bytes })
    }

    fn resize(&mut self, actual_bytes: usize) -> Result<(), String> {
        if actual_bytes > self.reserved_bytes {
            return Err("prepared mesh exceeded its worst-case expanded-byte reservation".into());
        }
        let released = self.reserved_bytes - actual_bytes;
        if released != 0 {
            PREPARED_MESH_BYTES.fetch_sub(released, Ordering::AcqRel);
            self.reserved_bytes = actual_bytes;
        }
        Ok(())
    }
}

impl Drop for PreparedMeshBudget {
    fn drop(&mut self) {
        PREPARED_MESH_BYTES.fetch_sub(self.reserved_bytes, Ordering::AcqRel);
        PREPARED_MESH_COUNT.fetch_sub(1, Ordering::AcqRel);
    }
}

/// Opaque native viewport allocation exposed through the C ABI.
#[cfg(target_os = "macos")]
pub struct LatticeViewport {
    pub(crate) controller: ViewportController,
}

/// Non-macOS placeholder keeps the C ABI buildable for static validation.
#[cfg(not(target_os = "macos"))]
pub struct LatticeViewport {
    _private: (),
}

pub(crate) fn is_main_thread() -> bool {
    #[cfg(target_os = "macos")]
    {
        objc2::MainThreadMarker::new().is_some()
    }
    #[cfg(not(target_os = "macos"))]
    {
        false
    }
}

#[cfg(target_os = "macos")]
pub(crate) fn native_view_pointer(viewport: &LatticeViewport) -> *mut c_void {
    std::ptr::from_ref(viewport.controller.native_view())
        .cast_mut()
        .cast()
}

#[cfg(not(target_os = "macos"))]
pub(crate) fn native_view_pointer(_viewport: &LatticeViewport) -> *mut c_void {
    std::ptr::null_mut()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prepared_mesh_budget_is_bounded_and_released() {
        let mut permits = Vec::new();
        for _ in 0..PREPARED_MESH_COUNT_LIMIT {
            let mut permit = PreparedMeshBudget::reserve().unwrap();
            permit.resize(1).unwrap();
            permits.push(permit);
        }
        assert!(PreparedMeshBudget::reserve().unwrap_err().contains("limit"));
        drop(permits);
        let permit = PreparedMeshBudget::reserve().unwrap();
        drop(permit);
        assert_eq!(PREPARED_MESH_COUNT.load(Ordering::Acquire), 0);
        assert_eq!(PREPARED_MESH_BYTES.load(Ordering::Acquire), 0);
    }
}
