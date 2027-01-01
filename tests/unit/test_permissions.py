"""Checks roles, the audit log, the emergency switch and the expiry of old previews. No AI is used.

Run with: .venv\\Scripts\\python -m pytest tests/unit/test_permissions.py
Edit here: when you change who can do what in app/actions/permissions.py.
"""
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

import pytest

from app.actions.confirm import SWITCHED_OFF, actions_are_on, confirm_action, save_proposal, switch_actions
from app.actions.find_claim import find_section
from app.actions.permissions import MAY, USERS, may
from app.actions.propose import Proposal
from app.config import ACTION_EXPIRES_MINUTES
from app.database import connect, prepare_database
from app.ingest.import_sops import import_sops
from app.rules.load_rules import load_rules

STATUS = Proposal("status_update", "CLM-1010", old_status="Under Review", new_status="Approved")
TICKET = Proposal("ticket", "CLM-1006", category="Payment issue", description="The customer has not been paid.")
QUESTION = Proposal("manager_question", description="Can we pay in cash?")


@pytest.fixture
def connection(tmp_path):
    prepare_database(tmp_path / "test.db")
    with closing(connect(tmp_path / "test.db")) as opened:
        import_sops(opened)
        load_rules(opened)
        yield opened


def confirm(connection, proposal, staff_name):
    return confirm_action(connection, save_proposal(connection, proposal, staff_name), staff_name)


def status(connection):
    return connection.execute("SELECT status FROM claims WHERE claim_id = 'CLM-1010'").fetchone()[0]


def last_entry(connection):
    return dict(connection.execute("SELECT * FROM audit_log ORDER BY log_id DESC LIMIT 1").fetchone())


@pytest.mark.parametrize("staff_name, kind, allowed", [
    ("executive_1", "status_update", False), ("manager_1", "status_update", True), ("admin_1", "status_update", False),
    ("executive_1", "ticket", True), ("executive_1", "see_log", False), ("manager_1", "switch_actions", False),
    ("somebody", "ticket", False), ("manager", "status_update", False), ("", "ticket", False),
])
def test_who_may_do_what(staff_name, kind, allowed):
    assert may(staff_name, kind) is allowed


def test_the_roles_agree_with_the_sop(connection):
    text = find_section(connection, "Who can change a status")["text"]
    assert "Only a claims manager can change the status" in text
    assert [role for role in MAY if "status_update" in MAY[role]] == ["manager"]
    assert set(USERS.values()) == set(MAY)


@pytest.mark.parametrize("staff_name", ["executive_1", "admin_1", "somebody"])
def test_only_a_manager_can_confirm_a_status_change(connection, staff_name):
    result = confirm(connection, STATUS, staff_name)
    assert not result.saved and "Only a claims manager" in result.text
    assert status(connection) == "Under Review"
    assert last_entry(connection)["outcome"] == "refused" and last_entry(connection)["staff_name"] == staff_name


def test_a_refused_click_does_not_use_up_the_action(connection):
    """A manager can still confirm it."""
    action_id = save_proposal(connection, STATUS, "executive_1")
    assert not confirm_action(connection, action_id, "executive_1").saved
    assert confirm_action(connection, action_id, "manager_1").saved


@pytest.mark.parametrize("proposal", [TICKET, QUESTION], ids=["ticket", "question"])
def test_an_executive_can_raise_a_ticket_and_send_a_question(connection, proposal):
    assert confirm(connection, proposal, "executive_1").saved


def test_the_log_shows_who_and_before_and_after(connection):
    confirm(connection, STATUS, "manager_1")
    entry = last_entry(connection)
    assert (entry["staff_name"], entry["role"], entry["claim_id"]) == ("manager_1", "manager", "CLM-1010")
    assert (entry["before"], entry["after"], entry["outcome"]) == ("Under Review", "Approved", "done")


def test_the_change_and_its_log_entry_are_saved_together_or_not_at_all(connection):
    connection.execute("CREATE TRIGGER broken BEFORE INSERT ON audit_log BEGIN SELECT RAISE(ABORT, 'test'); END")
    assert not confirm(connection, STATUS, "manager_1").saved
    assert status(connection) == "Under Review"


@pytest.mark.parametrize("command", ["DELETE FROM audit_log", "UPDATE audit_log SET staff_name = 'x'"])
def test_the_log_cannot_be_changed(connection, command):
    confirm(connection, TICKET, "manager_1")
    with pytest.raises(sqlite3.IntegrityError, match="The log is never"):
        connection.execute(command)


def test_the_switch_stops_every_kind_of_change(connection):
    assert switch_actions(connection, False, "admin_1")
    for proposal in (STATUS, TICKET, QUESTION):
        assert SWITCHED_OFF in confirm(connection, proposal, "manager_1").text
    assert switch_actions(connection, True, "admin_1") and confirm(connection, STATUS, "manager_1").saved


@pytest.mark.parametrize("staff_name", ["executive_1", "manager_1", "somebody"])
def test_only_an_admin_can_use_the_switch(connection, staff_name):
    assert not switch_actions(connection, False, staff_name)
    assert actions_are_on(connection) and last_entry(connection)["outcome"] == "refused"


@pytest.mark.parametrize("minutes, saved", [(ACTION_EXPIRES_MINUTES + 1, False), (ACTION_EXPIRES_MINUTES - 1, True)])
def test_an_old_preview_cannot_be_confirmed(connection, minutes, saved):
    action_id = save_proposal(connection, STATUS, "manager_1")
    created = (datetime.now() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    with connection:
        connection.execute("UPDATE pending_actions SET created_at = ?", (created,))
    result = confirm_action(connection, action_id, "manager_1")
    assert result.saved is saved and ("Please ask again" in result.text) is not saved


def test_our_error_log_has_no_personal_data(connection, caplog):
    proposal = Proposal("ticket", "CLM-1006", category="Complaint", description="Call Anil Deshmukh on 00000 01006")
    action_id = save_proposal(connection, proposal, "manager_1")
    connection.execute("CREATE TRIGGER broken BEFORE INSERT ON tickets BEGIN SELECT RAISE(ABORT, 'test'); END")
    confirm_action(connection, action_id, "manager_1")
    assert "was not saved" in caplog.text and "Anil" not in caplog.text and "01006" not in caplog.text
