"""Version and truth vocabularies shared by canonical engineering state."""

from enum import StrEnum


CURRENT_SCHEMA_VERSION = 3


class EngineeringStatus(StrEnum):
    """Truthful result states used by every new engineering record.

    ``PASS`` is deliberately distinct from missing, unsupported, unavailable,
    and failed execution.  Callers must never collapse those states.
    """

    PASS = "pass"
    FAIL = "fail"
    WARNING = "warning"
    NOT_APPLICABLE = "not_applicable"
    NOT_EVALUATED = "not_evaluated"
    UNSUPPORTED = "unsupported"
    UNAVAILABLE = "unavailable"
    EXECUTION_ERROR = "execution_error"


class CapabilityTierName(StrEnum):
    EXECUTABLE_GEOMETRY = "executable_geometry"
    GEOMETRY_MEASURED = "geometry_measured"
    ASSEMBLY_CHECKED = "assembly_checked"
    SIMULATION_PERFORMED = "simulation_performed"
    MANUFACTURING_PLAN_GENERATED = "manufacturing_plan_generated"
    PHYSICALLY_VALIDATED = "physically_validated"
    HUMAN_RELEASED = "human_released"
