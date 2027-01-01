"""Everything that saves: it keeps an action as waiting, and makes the change when a person confirms.

This is the only file that changes claims or tickets, and nothing in app/assistant/ may import it.
Used by: app/terminal.py and app/ui/chat.py.
Edit here: what happens on Confirm or Cancel, and what the audit log keeps.
What the SOP allows is decided in propose.py, and who may do it in permissions.py.
"""
import logging
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

from app.actions.find_claim import find_claim
from app.actions.permissions import may, role_of
from app.actions.propose import MANAGERS_ONLY, Proposal, find_obstacle
from app.config import ACTION_EXPIRES_MINUTES

SWITCHED_OFF = "All changes are switched off by an admin at the moment."


@dataclass
class Result:
    """saved is True only for the one click that made the change."""
    saved: bool
    text: str


class Stopped(Exception):
    """The change is no longer allowed. Raising this undoes everything that was saved so far."""


def save_proposal(connection: sqlite3.Connection, proposal: Proposal, staff_name: str) -> int:
    """Keep a proposal as waiting and return its number. Claims and tickets stay as they are."""
    with connection:
        saved = connection.execute(
            """INSERT INTO pending_actions
               (kind, claim_id, old_status, new_status, category, description, state, created_by, created_at)
               VALUES (:kind, :claim_id, :old_status, :new_status, :category, :description, 'waiting', :by, :at)""",
            {**asdict(proposal), "by": staff_name, "at": now()},
        )
    return saved.lastrowid


def confirm_action(connection: sqlite3.Connection, action_id: int, staff_name: str) -> Result:
    """Make the change, once. Marking the action as done and the change itself are saved together, or not at all."""
    try:
        with connection:  # one transaction: an error anywhere below undoes all of it
            if not close_action(connection, action_id, "done", staff_name):
                return Result(False, explain_closed(connection, action_id))
            action = connection.execute("SELECT * FROM pending_actions WHERE action_id = ?", (action_id,)).fetchone()
            check_person_and_time(connection, action, staff_name)
            if action["kind"] == "ticket":
                text = create_ticket(connection, action)
            elif action["kind"] == "status_update":
                text = change_status(connection, action)
            else:
                text = save_question(connection, action)
            connection.execute("UPDATE pending_actions SET result = ? WHERE action_id = ?", (text, action_id))
            write_log(connection, staff_name, action["kind"], "done", action["claim_id"], action["old_status"],
                      action["new_status"] or text)
        return Result(True, text)
    except Stopped as reason:
        with connection:  # everything above was undone, so the refusal is saved on its own
            write_log(connection, staff_name, action["kind"], "refused", action["claim_id"], action["old_status"],
                      reason=str(reason))
        return Result(False, f"Nothing was changed. {reason}")
    except sqlite3.Error:
        logging.exception("Action %s was not saved", action_id)  # for us; staff get a plain message
        return Result(False, "Nothing was changed, because it could not be saved. Please try again.")


def check_person_and_time(connection: sqlite3.Connection, action: sqlite3.Row, staff_name: str) -> None:
    """Stop if changes are switched off, if this person may not do it, or if the preview is too old."""
    if not actions_are_on(connection):
        raise Stopped(SWITCHED_OFF)
    if not may(staff_name, action["kind"]):
        raise Stopped(MANAGERS_ONLY if action["kind"] == "status_update" else "Your role may not do this.")
    oldest = datetime.now() - timedelta(minutes=ACTION_EXPIRES_MINUTES)
    if datetime.fromisoformat(action["created_at"]) < oldest:
        raise Stopped(f"The preview is older than {ACTION_EXPIRES_MINUTES} minutes. Please ask again.")


def actions_are_on(connection: sqlite3.Connection) -> bool:
    return connection.execute("SELECT is_on FROM action_switch").fetchone()[0] == 1


def switch_actions(connection: sqlite3.Connection, is_on: bool, staff_name: str) -> bool:
    """The emergency switch. Returns False, and changes nothing, if this person may not use it."""
    allowed = may(staff_name, "switch_actions")
    with connection:
        before = "on" if actions_are_on(connection) else "off"
        if allowed:
            connection.execute("UPDATE action_switch SET is_on = ?", (int(is_on),))
        write_log(connection, staff_name, "switch_actions", "done" if allowed else "refused", before=before,
                  after="on" if is_on else "off")
    return allowed


def write_log(connection: sqlite3.Connection, staff_name: str, what: str, outcome: str, claim_id: str | None = None,
              before: str | None = None, after: str | None = None, reason: str | None = None) -> None:
    """Add one line to the audit log. It runs inside the caller's transaction, so both are saved or neither."""
    connection.execute(
        """INSERT INTO audit_log (at, staff_name, role, what, claim_id, before, after, outcome, reason)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (now(), staff_name, role_of(staff_name), what, claim_id, before, after, outcome, reason))


def cancel_action(connection: sqlite3.Connection, action_id: int, staff_name: str) -> Result:
    with connection:
        if close_action(connection, action_id, "cancelled", staff_name):
            return Result(False, "The action was cancelled. Nothing was changed.")
        return Result(False, explain_closed(connection, action_id))


def close_action(connection: sqlite3.Connection, action_id: int, state: str, staff_name: str) -> bool:
    """Mark a waiting action as done or cancelled. False if it was not waiting any more.

    This makes two clicks safe. Checking and marking are one step, so only one click can find it waiting.
    """
    changed = connection.execute(
        """UPDATE pending_actions SET state = ?, decided_by = ?, decided_at = ?
           WHERE action_id = ? AND state = 'waiting'""", (state, staff_name, now(), action_id))
    return changed.rowcount == 1


def explain_closed(connection: sqlite3.Connection, action_id: int) -> str:
    """Why an action can't be confirmed or cancelled any more."""
    row = connection.execute("SELECT state, result FROM pending_actions WHERE action_id = ?", (action_id,)).fetchone()
    if row is None:
        return "There is no such action. Nothing was changed."
    if row["state"] == "done":  # after a double click, staff may see only this second reply
        return f"This was already confirmed. {row['result']} Nothing was changed this time."
    return "This was cancelled, so nothing was changed."


def create_ticket(connection: sqlite3.Connection, action: sqlite3.Row) -> str:
    """Save the ticket under the next number. Nobody else can take it: others must wait until this is saved."""
    last = connection.execute("SELECT MAX(CAST(SUBSTR(ticket_id, 5) AS INTEGER)) FROM tickets").fetchone()[0] or 0
    ticket_id = f"TKT-{last + 1}"
    connection.execute(
        """INSERT INTO tickets (ticket_id, claim_id, category, description, status, created_by, created_date)
           VALUES (?, ?, ?, ?, 'Open', ?, ?)""",
        (ticket_id, action["claim_id"], action["category"], action["description"], action["decided_by"],
         date.today().isoformat()))
    return f"Ticket {ticket_id} was created" + (f" for {action['claim_id']}." if action["claim_id"] else ".")


def change_status(connection: sqlite3.Connection, action: sqlite3.Row) -> str:
    """Check everything again first, because the claim may have changed since the preview."""
    claim_id, old_status, new_status = action["claim_id"], action["old_status"], action["new_status"]
    claim = find_claim(connection, claim_id)
    if claim["status"] != old_status:
        raise Stopped(f"{claim_id} is {claim['status']} now, not {old_status}. Please ask again.")
    obstacle, _ = find_obstacle(connection, claim, new_status)
    if obstacle:
        raise Stopped(obstacle)
    connection.execute("UPDATE claims SET status = ? WHERE claim_id = ?", (new_status, claim_id))
    return f"{claim_id} moved from {old_status} to {new_status}."


def save_question(connection: sqlite3.Connection, action: sqlite3.Row) -> str:
    connection.execute("INSERT INTO manager_questions (question, asked_by, asked_date) VALUES (?, ?, ?)",
                       (action["description"], action["decided_by"], date.today().isoformat()))
    return "The question was added to the claims manager's list."


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")
