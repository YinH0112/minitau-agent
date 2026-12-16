from dataclasses import dataclass
from time import time
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["success", "failure", "correction"]
    keywords: list[str] = Field(min_length=1, max_length=12)
    action: str = Field(min_length=1, max_length=240)
    condition: str = Field(default="", max_length=120)
    evidence_step: int = Field(ge=0)


class ExperienceRecord(Candidate):
    schema_version: Literal[1] = 1
    id: str = Field(default_factory=lambda: uuid4().hex[:12], pattern=r"^[\w-]{1,64}$")
    success_count: int = Field(default=0, ge=0)
    failure_count: int = Field(default=0, ge=0)
    updated_at: float = Field(default_factory=time, allow_inf_nan=False)


@dataclass(frozen=True)
class RetrievalResult:
    records: list[ExperienceRecord]
    block: str
