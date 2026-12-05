"""Expense engine read model; independent of HTTP and scheduler."""
from dataclasses import dataclass

@dataclass(frozen=True)
class ExpenseAllocation:
    expense_date: str
    player_id: str
    amount_paise: int
    source: str
