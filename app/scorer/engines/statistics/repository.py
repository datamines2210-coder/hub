"""Read-only statistics repository compatibility boundary.

Database query behavior is preserved exactly; no scoring writes.
"""
from ...database import (
    player_stats, period_stats, list_performance_benchmarks,
    save_performance_benchmarks, reset_performance_benchmarks,
)
