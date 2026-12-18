#ifndef LATTICE_SWIFT_BRIDGE_H
#define LATTICE_SWIFT_BRIDGE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define LATTICE_BRIDGE_ABI_VERSION 1
#define LATTICE_BRIDGE_PROTOCOL_VERSION 1
#define LATTICE_BRIDGE_ASSISTANT_PROTOCOL_VERSION 2
#define LATTICE_BRIDGE_HISTORY_PROTOCOL_VERSION 3
#define LATTICE_BRIDGE_AUTHORITY_PROTOCOL_VERSION 4
#define LATTICE_BRIDGE_SUPPORTED_PROTOCOL_VERSIONS "[1,2,3,4]"
#define LATTICE_BRIDGE_MAX_COMMAND_JSON_BYTES (1024u * 1024u)
#define LATTICE_BRIDGE_MAX_BASE_URL_BYTES (2u * 1024u)
#define LATTICE_BRIDGE_MAX_DISPLAY_NAME_BYTES 255u
#define LATTICE_BRIDGE_DEFAULT_EVENT_CAPACITY 2048u
#define LATTICE_BRIDGE_DEFAULT_EVENT_BYTE_CAPACITY (64u * 1024u * 1024u)
#define LATTICE_BRIDGE_DEFAULT_TRANSFER_COUNT_LIMIT 64u
#define LATTICE_BRIDGE_DEFAULT_TRANSFER_ITEM_LIMIT (256u * 1024u * 1024u)
#define LATTICE_BRIDGE_DEFAULT_TRANSFER_BYTE_LIMIT (512u * 1024u * 1024u)
#define LATTICE_BRIDGE_MAX_STL_INPUT_BYTES (256u * 1024u * 1024u)
#define LATTICE_BRIDGE_COMMAND_QUEUE_CAPACITY 128u
#define LATTICE_BRIDGE_MAX_ACTIVE_COMMANDS 8u
#define LATTICE_BRIDGE_MAX_OPEN_WORKSPACES 256u
#define LATTICE_BRIDGE_DOWNLOAD_CONCURRENCY_LIMIT 1u
#define LATTICE_BRIDGE_PREPARED_MESH_COUNT_LIMIT 16u
#define LATTICE_BRIDGE_PREPARED_MESH_BYTE_LIMIT (512u * 1024u * 1024u)
#define LATTICE_BRIDGE_ATTACHMENT_ITEM_LIMIT (5u * 1024u * 1024u)
#define LATTICE_BRIDGE_ATTACHMENT_AGGREGATE_LIMIT (20u * 1024u * 1024u)
#define LATTICE_BRIDGE_DESTROY_FALLBACK_TIMEOUT_MS 2000u

typedef struct LatticeRuntime LatticeRuntime;
typedef struct LatticeViewport LatticeViewport;
typedef struct LatticeByteTransfer LatticeByteTransfer;
typedef struct LatticePreparedMesh LatticePreparedMesh;
typedef uint64_t LatticeMeshId;

#define LATTICE_CAMERA_STATE_VERSION 1u

typedef struct LatticeCameraState {
    uint32_t version;
    float yaw_radians;
    float pitch_radians;
    float target_x;
    float target_y;
    float target_z;
    float distance;
} LatticeCameraState;

typedef void (*LatticeViewportCameraChangedCallback)(
    const LatticeCameraState *state,
    void *context
);
typedef void (*LatticeViewportSelectionChangedCallback)(
    LatticeMeshId mesh_id,
    void *context
);

typedef enum LatticeStandardView {
    LATTICE_STANDARD_VIEW_ISOMETRIC = 0,
    LATTICE_STANDARD_VIEW_FRONT = 1,
    LATTICE_STANDARD_VIEW_TOP = 2,
    LATTICE_STANDARD_VIEW_RIGHT = 3
} LatticeStandardView;

/*
 * Runtime handles are safe to call from Swift concurrency domains when Swift
 * still serializes destruction against all other calls. Creation starts local
 * Tokio infrastructure only; it performs no HTTP request and no model POST.
 *
 * error_out is optional. When non-null it must address writable `char *`
 * storage. The bridge first writes NULL, then on failure writes a Rust-owned
 * UTF-8 error that must be released exactly once with lattice_string_free.
 */
LatticeRuntime *lattice_runtime_create(const char *base_url,
                                       char **error_out);
LatticeRuntime *lattice_runtime_create_with_protocol(const char *base_url,
                                                     uint32_t protocol_version,
                                                     char **error_out);
bool lattice_runtime_send_json(LatticeRuntime *runtime,
                               const char *command_json,
                               char **error_out);

/*
 * Returns one Rust-owned UTF-8 JSON array and destructively drains exactly the
 * events in that array, in enqueue order. Empty and null-runtime drains return
 * an owned "[]" string. Always release the result with lattice_string_free.
 */
char *lattice_runtime_drain_events_json(LatticeRuntime *runtime);

/*
 * Transfer bytes never appear in command/event JSON. Taking removes the ID
 * from the runtime. The returned data pointer is borrowed, stable, and valid
 * only until lattice_byte_transfer_destroy; Swift must copy or consume it
 * first. A zero-length transfer may have an unspecified non-dereferenceable
 * data pointer. Taking the same ID twice fails. A taken handle continues to
 * count against this runtime's transfer count and aggregate-byte limits until
 * the handle is destroyed; taking cannot be used to bypass bounded memory.
 */
LatticeByteTransfer *lattice_runtime_take_transfer(LatticeRuntime *runtime,
                                                   uint64_t transfer_id,
                                                   char **error_out);
uint64_t lattice_runtime_stage_transfer(LatticeRuntime *runtime,
                                        const uint8_t *bytes,
                                        size_t length,
                                        const char *display_name,
                                        char **error_out);
/*
 * Workspace-owned staging is required for assistant uploads. A transfer
 * staged here can be consumed only by a command carrying the same workspace
 * identifier, preventing one open document from claiming another's bytes.
 */
uint64_t lattice_runtime_stage_transfer_for_workspace(
    LatticeRuntime *runtime,
    const char *workspace_id,
    const uint8_t *bytes,
    size_t length,
    const char *display_name,
    char **error_out);
bool lattice_runtime_discard_transfer(LatticeRuntime *runtime,
                                      uint64_t transfer_id);
const uint8_t *lattice_byte_transfer_data(const LatticeByteTransfer *transfer);
size_t lattice_byte_transfer_length(const LatticeByteTransfer *transfer);
void lattice_byte_transfer_destroy(LatticeByteTransfer *transfer);

/*
 * Shutdown bypasses the bounded command queue, cancels and drains tracked
 * tasks, and stops only a backend child this runtime started. timeout_ms is the
 * caller's complete wait budget. A false result leaves the handle valid so the
 * caller may wait again or destroy it. Destroy signals shutdown and waits no
 * longer than LATTICE_BRIDGE_DESTROY_FALLBACK_TIMEOUT_MS before detaching the
 * worker; it never blocks forever. Destroy accepts NULL.
 */
bool lattice_runtime_shutdown(LatticeRuntime *runtime,
                              uint32_t timeout_ms,
                              char **error_out);
void lattice_runtime_destroy(LatticeRuntime *runtime);

/*
 * Every viewport operation below, including create, native-view access, mesh
 * insertion/removal, camera mutation, and destroy, must execute on the AppKit
 * main thread. Off-main fallible calls fail; off-main void calls are ignored.
 * An off-main destroy does not consume the handle, allowing a correct main-
 * thread destroy later. Never mark the Swift viewport wrapper Sendable.
 */
LatticeViewport *lattice_viewport_create(char **error_out);

/*
 * Returns the actual borrowed NSView/MTKView object pointer. Swift must use an
 * unretained conversion, must not release it, and must keep the viewport handle
 * alive for at least as long as the hosted view.
 */
void *lattice_viewport_native_view(LatticeViewport *viewport);

/*
 * lattice_stl_prepare copies and admits ASCII/binary STL input using CPU only;
 * it may run off-main. In-flight preparation reserves the per-STL worst-case
 * expanded vertex size before parsing; all live prepared handles are bounded
 * process-wide by the count and byte macros above.
 * lattice_viewport_insert_prepared_mesh transfers
 * ownership of every non-null prepared mesh at function entry and consumes it
 * on both success and failure. Do not destroy or reuse that mesh afterward.
 * A successful insertion returns a stable nonzero ID; failure returns zero.
 *
 * Transactional version replacement is a Swift responsibility: insert every
 * new mesh first, remove all newly inserted IDs if any insertion fails, and
 * remove prior IDs only after the complete new set was inserted.
 */
LatticePreparedMesh *lattice_stl_prepare(const uint8_t *bytes,
                                         size_t length,
                                         const char *display_name,
                                         char **error_out);
void lattice_prepared_mesh_destroy(LatticePreparedMesh *mesh);
LatticeMeshId lattice_viewport_insert_prepared_mesh(
    LatticeViewport *viewport,
    LatticePreparedMesh *mesh,
    char **error_out);
bool lattice_viewport_remove_mesh(LatticeViewport *viewport,
                                  LatticeMeshId mesh_id);
void lattice_viewport_clear(LatticeViewport *viewport);
void lattice_viewport_fit_all(LatticeViewport *viewport);
void lattice_viewport_set_standard_view(LatticeViewport *viewport,
                                        int32_t view);
void lattice_viewport_set_wireframe(LatticeViewport *viewport, bool enabled);

/*
 * Camera command deltas are finite, safely clamped, and redraw immediately.
 * Non-finite values are ignored. Camera state version 1 validates every field,
 * normalizes yaw, clamps pitch away from projection singularities, and clamps
 * distance to the currently loaded scene. Candidate state is committed only
 * when it produces finite, nondegenerate view and projection matrices. The
 * canonical Top yaw/pitch pair restores exact Top semantics without changing
 * the version-1 struct layout. get/set return false on invalid handles,
 * wrong-thread calls, null state pointers, or invalid state input.
 */
void lattice_viewport_orbit_by(LatticeViewport *viewport,
                               float delta_x_points,
                               float delta_y_points);
void lattice_viewport_pan_by(LatticeViewport *viewport,
                             float delta_x_points,
                             float delta_y_points);
void lattice_viewport_zoom_by(LatticeViewport *viewport,
                              float logarithmic_delta);
bool lattice_viewport_get_camera_state(LatticeViewport *viewport,
                                       LatticeCameraState *state_out);
bool lattice_viewport_set_camera_state(LatticeViewport *viewport,
                                       const LatticeCameraState *state);

/*
 * Callbacks execute synchronously on the AppKit main thread, after internal
 * scene borrows and Rust exclusive references have ended, and may reenter
 * non-destructive viewport APIs.
 * A callback must not destroy its source viewport before it returns. Passing
 * NULL clears a callback; clear callbacks before releasing their context.
 * Destroy clears both callbacks before releasing native viewport state.
 */
void lattice_viewport_set_camera_changed_callback(
    LatticeViewport *viewport,
    LatticeViewportCameraChangedCallback callback,
    void *context
);

/* Mesh ID 0 clears selection. `focus` is ignored when clearing. */
bool lattice_viewport_select_mesh(LatticeViewport *viewport,
                                  LatticeMeshId mesh_id,
                                  bool focus);
void lattice_viewport_set_selection_changed_callback(
    LatticeViewport *viewport,
    LatticeViewportSelectionChangedCallback callback,
    void *context
);

/* Requests a Metal redraw without changing scene state. */
void lattice_viewport_request_redraw(LatticeViewport *viewport);
void lattice_viewport_destroy(LatticeViewport *viewport);

/* Accepts NULL. Pass only owned strings returned by this bridge. */
void lattice_string_free(char *value);

/*
 * Static NUL-terminated UTF-8 strings owned for process lifetime. Never pass
 * either static pointer to lattice_string_free.
 */
const char *lattice_bridge_version(void);
uint32_t lattice_bridge_abi_version(void);
const char *lattice_bridge_capabilities_json(void);

/*
 * All non-null opaque handles and owned allocations must be destroyed exactly
 * once. Reusing a pointer after destroy, double-destroying a dangling pointer,
 * or supplying an unreadable/non-NUL-terminated pointer is outside the C ABI
 * contract. Null handles and documented null buffers fail safely.
 *
 * The version-1 command/event schema is authoritative in the adjacent
 * PROTOCOL.md. Incoming object fields unknown to version 1 are ignored.
 */

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* LATTICE_SWIFT_BRIDGE_H */
