"""Read-only match facts consumed by other Scorer engines."""
from dataclasses import dataclass

@dataclass(frozen=True)
class CompletedMatchFact:
    match_id: str
    completed_at: int
    player_ids: tuple[str, ...]
    status: str = "completed"

    def __post_init__(self):
        if self.status != "completed":
            raise ValueError("Only completed matches may be published as facts")
