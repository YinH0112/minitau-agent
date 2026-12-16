from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class VerificationKind(StrEnum):
    FILE = "file"
    TEST = "test"
    BUILD = "build"
    COMMAND = "command"
    SEMANTIC = "semantic"


class VerificationStatus(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    FAILED = "failed"
    STALE = "stale"
    UNKNOWN = "unknown"


class ChecklistItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: VerificationKind
    target: str = Field(default="", max_length=240)
    full_suite: bool = False


@dataclass(frozen=True)
class VerificationEvidence:
    status: VerificationStatus
    workspace_revision: int
    step: int
