"""Domain boundary for Players & Matches.

HTTP handlers remain in the compatibility router. Transactional persistence is
exposed via repository, never duplicated across independent connections.
"""
from . import repository

__all__ = ["repository"]
