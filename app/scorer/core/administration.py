"""Legacy administrative persistence interface.

Keep the existing function objects and transaction semantics unchanged.
"""
from ..database import (
    set_player_access, get_player_by_login, invalidate_player_sessions,
    log_auth_event, log_rows, session_rows, cleanup_old_logs,
    run_daily_log_cleanup, SESSION_IDLE_SECONDS, create_album_item,
    update_album_item, delete_album_item, update_scorer_admin_identity,
    revoke_session, revoke_all_player_sessions, delete_player_account,
    admin_dashboard_summary,
)
