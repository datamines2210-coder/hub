"""Players & Matches persistence boundary.

The existing SQLite functions are delegated unchanged. Scoring event idempotency,
transactions, completion and undo remain in database.py until separately proven
safe to relocate. No database migrations or cross-service imports are introduced.
"""
from ...database import (
    create_player,
    update_player,
    create_team,
    update_team_players,
    create_match,
    update_match,
    update_match_details,
    delete_match,
    add_point,
    undo_point,
    match_detail,
    set_player_picture,
    create_match_batch,
    adjust_error,
    decrement_side_point,
    decrement_winning_point,
    client_event_begin,
    client_event_complete,
    client_event_fail,
    complete_live_match,
)

__all__ = ['create_player', 'update_player', 'create_team', 'update_team_players', 'create_match', 'update_match', 'update_match_details', 'delete_match', 'add_point', 'undo_point', 'match_detail', 'set_player_picture', 'create_match_batch', 'adjust_error', 'decrement_side_point', 'decrement_winning_point', 'client_event_begin', 'client_event_complete', 'client_event_fail', 'complete_live_match']
