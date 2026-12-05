"""Stable Scorer persistence facade.

The SQLite connection and schema remain owned by app.scorer.database.
No second connection pool or database is created.
"""
from ..database import DB_PATH, init_db, connect, row, rows

__all__ = ["DB_PATH", "init_db", "connect", "row", "rows"]
