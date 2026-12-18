"""Frozen byte identities for deterministic built-in reference fixtures."""

from __future__ import annotations


CAMERA_CATALOG_ARTIFACT_ID = "inp-rpi-hq-camera-mount-v1"
CAMERA_CATALOG_PATH = "inputs/catalog-camera-rpi-hq-camera-mount-v1.step"
CAMERA_CATALOG_SHA256 = (
    "285b2d27d191bdcca65351fe9302285459630cb26195e6c50132a12010e0684f"
)
CAMERA_CATALOG_SIZE_BYTES = 34_427
CAMERA_INTERFACE_SCOPE = "mounting_interface_only"
CAMERA_CATALOG_ENVELOPE_MM = (38.0, 38.0, 18.4)


def camera_catalog_provenance() -> dict[str, object]:
    """Return a fresh copy of the exact serialized catalog provenance."""

    return {
        "source": "lattice.catalog.rpi_hq_camera_mount_fixture",
        "approval": "catalog_approved",
        "generator": "cadquery.rpi_hq_camera_mounting_board",
        "catalog_key": "rpi-hq-cam-v1",
        "scope": CAMERA_INTERFACE_SCOPE,
        "dimensions_mm": [38.0, 38.0, 1.6],
        "mount_points_mm": [
            [-15.0, -15.0],
            [-15.0, 15.0],
            [15.0, -15.0],
            [15.0, 15.0],
        ],
        "hole_diameter_mm": 2.7,
    }
