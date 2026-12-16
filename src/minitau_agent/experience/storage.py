import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

from minitau_agent.events import PolicyWarningEvent

from .models import ExperienceRecord
from .sanitizer import safe


class ExperienceStore:
    """Single writer per project. Never follow a memory path outside its project."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.path = self.root / ".minitau" / "memory" / "experiences.jsonl"
        self.records: list[ExperienceRecord] = []
        self.warnings: list[PolicyWarningEvent] = []

    def _check(self) -> None:
        if self.path.resolve() != self.path:
            raise OSError("Unexpected memory path")

    def load(self) -> None:
        self._check()
        self.records.clear()
        self.warnings.clear()
        if not self.path.exists():
            return
        with self.path.open("rb") as stream:
            for line in stream:
                try:
                    record = ExperienceRecord.model_validate_json(line)
                    if not safe(record.model_dump_json()):
                        raise ValueError
                    self.records.append(record)
                except ValueError:
                    self.warnings.append(
                        PolicyWarningEvent(
                            module="memory", message="Ignored invalid or sensitive memory row."
                        )
                    )

    def upsert(self, record: ExperienceRecord) -> bool:
        if not safe(record.model_dump_json()):
            raise ValueError("Sensitive memory")
        for existing in self.records:
            if (record.kind, record.action, record.condition) == (
                existing.kind,
                existing.action,
                existing.condition,
            ):
                existing.updated_at = time()
                existing.keywords = record.keywords
                return False
        self.records.append(record)
        return True

    def save(self) -> None:
        self._check()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf8", dir=self.path.parent, delete=False
            ) as tmp:
                temp_path = Path(tmp.name)
                for record in self.records:
                    row = record.model_dump_json()
                    if not safe(row):
                        raise ValueError("Sensitive memory")
                    tmp.write(row + "\n")
            os.replace(tmp.name, self.path)
        finally:
            if temp_path:
                temp_path.unlink(missing_ok=True)
