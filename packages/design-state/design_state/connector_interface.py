from __future__ import annotations

from typing import Literal

from .ids import PREFIXES
from .models import Entity, ENTITY_TYPES

# Register the type prefix dynamically
PREFIXES["connector_interface"] = "con"


class ConnectorInterface(Entity):
    """A connector interface entity."""

    type: Literal["connector_interface"] = "connector_interface"
    connector_type: str
    keepout_envelope_mm: list[float]
    insertion_axis: str
    plug_envelope_mm: list[float]
    tolerance_mm: float

    def depends_on(self) -> list[str]:
        return []


# Register the entity class dynamically for parse_entity
ENTITY_TYPES["connector_interface"] = ConnectorInterface
