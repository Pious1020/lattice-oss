# Factory helpers for tests
from typing import Dict, Any, Tuple, List
from design_state import (
    Component, Interface, PartSpec, Frame, Transform
)

def make_interface(id: str = "ifc-t-holes", component: str = "cmp-x", pattern: str = "rect", n: int = 4, pitch: float = 30.0, dia: float = 3.4, **spec_overrides) -> Interface:
    pass

def make_part_spec(id: str, component: str, template: str = "plate", **spec_overrides) -> PartSpec:
    pass

def make_fastener(thread: str = "M3", length: float = 8.0, qty: int = 4, **spec_overrides) -> Component:
    pass

def make_frame_pair() -> Tuple[Frame, Frame, Transform]:
    pass

def make_minimal_assembly() -> Tuple[List[Any], Dict[str, Any]]:
    pass
