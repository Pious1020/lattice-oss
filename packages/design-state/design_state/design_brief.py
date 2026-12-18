from typing import Literal
from pydantic import field_validator
from design_state.models import Entity


class DesignBrief(Entity):
    type: Literal["design_brief"] = "design_brief"
    project: str
    text: str

    @field_validator("project")
    @classmethod
    def _project_prefix(cls, v: str) -> str:
        if not v.startswith("prj-"):
            raise ValueError(f"project id must start with 'prj-': {v}")
        return v

    @field_validator("text")
    @classmethod
    def _text_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("text must not be empty or blank")
        return v

    def depends_on(self) -> list[str]:
        return [self.project]
