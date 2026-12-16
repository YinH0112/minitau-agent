from enum import IntEnum


class InterventionLevel(IntEnum):
    NONE = 0
    WARNING = 1
    REFLECTION = 2
    STOP = 3

    def advance(self) -> "InterventionLevel":
        return InterventionLevel(min(3, self + 1))

    @property
    def prompt(self) -> str:
        return (
            "",
            "[Loop Guard WARNING] Repeated action without progress. Try a different approach.",
            "[Loop Guard REFLECTION] Reassess the root cause. Change strategy before retrying.",
            "[Loop Guard STOP] Stopped after repeated actions without progress.",
        )[self]
