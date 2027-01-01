"""Who can do what. It only answers the question; confirm.py enforces it.

Used by: app/actions/confirm.py and app/ui/chat.py.
Edit here: to add a demo user, or to change what a role may do. STS-01, section 3 must say the same.

The user comes from the app's own selector, never from the chat text or the AI. It is a demo, not a login.
"""
USERS = {"executive_1": "executive", "manager_1": "manager", "admin_1": "admin"}

MAY = {
    "executive": {"ticket", "manager_question"},
    "manager": {"ticket", "manager_question", "status_update", "see_log"},
    "admin": {"ticket", "manager_question", "see_log", "switch_actions"},  # no status changes: STS-01 names managers only
}


def role_of(staff_name: str) -> str:
    return USERS.get(staff_name, "unknown")


def may(staff_name: str, what: str) -> bool:
    """what is the kind of an action, "see_log" or "switch_actions". An unknown user may do nothing."""
    return what in MAY.get(role_of(staff_name), set())
