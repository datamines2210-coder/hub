"""Statistics engine must not mutate match or expense records."""
from dataclasses import dataclass

@dataclass(frozen=True)
class StatisticsPeriod:
    start_date: str
    end_date: str
    player_id: str = ""
