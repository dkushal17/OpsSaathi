"""Checks that only a confirmation changes something, and only once. No AI is used.

Run with: .venv\\Scripts\\python -m pytest tests/unit/test_confirm.py
Edit here: when you add an action, or change what Confirm saves.
Every action has the same tests: success, no confirmation, two confirmations, cancelled, and a failure halfway.
"""
import re
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from threading import Barrier

import pytest

from app.actions.confirm import cancel_action, confirm_action, save_proposal
from app.actions.propose import TICKET_CATEGORIES, Proposal, propose_ticket
from app.config import PROJECT_FOLDER
from app.database import connect, prepare_database
from app.ingest.import_sops import import_sops
from app.rules.load_rules import load_rules

NOT_PAID = "The claim was approved, but the customer has not been paid."
TICKET = Proposal("ticket", "CLM-1006", category="Payment issue", description=NOT_PAID)
STATUS = Proposal("status_update", "CLM-1010", old_status="Under Review", new_status="Approved")
QUESTION = Proposal("manager_question", description="Who can approve a claim of ₹10,00,000?")
each_kind = pytest.mark.parametrize("proposal", [TICKET, STATUS, QUESTION], ids=lambda proposal: proposal.kind)


@pytest.fixture(scope="module")
def prepared_file(tmp_path_factory):
    file = tmp_path_factory.mktemp("confirm") / "test.db"
    prepare_database(file)
    with closing(connect(file)) as opened:
        import_sops(opened)
        load_rules(opened)
    return file


@pytest.fixture
def database_file(prepared_file, tmp_path):
    """Each test gets its own copy, because confirming changes the database."""
    return shutil.copy(prepared_file, tmp_path / "copy.db")


@pytest.fixture
def connection(database_file):
    with closing(connect(database_file)) as opened:
        yield opened


def everything(connection):
    """All rows that an action could change."""
    return {tuple(row) for table in ("claims", "claim_documents", "tickets", "manager_questions")
            for row in connection.execute(f"SELECT '{table}', * FROM {table}")}


def state_of(connection, action_id):
    return connection.execute("SELECT state FROM pending_actions WHERE action_id = ?", (action_id,)).fetchone()[0]


@each_kind
def test_nothing_changes_without_a_confirmation(connection, proposal):
    before = everything(connection)
    action_id = save_proposal(connection, proposal, "manager_1")
    assert state_of(connection, action_id) == "waiting"
    assert everything(connection) == before


@pytest.mark.parametrize("proposal, new_row, message", [
    (TICKET, ("tickets", "TKT-505", "CLM-1006", "Payment issue", NOT_PAID, "Open", "manager_1", date.today().isoformat()),
     "Ticket TKT-505 was created for CLM-1006."),
    (STATUS, ("claims", "CLM-1010", "POL-H-7002", "Meena Iyer", "00000 01010", "health_illness", 100000,
              "2026-12-05", "2026-12-11", "Approved"), "CLM-1010 moved from Under Review to Approved."),
    (QUESTION, ("manager_questions", 1, QUESTION.description, "manager_1", date.today().isoformat()),
     "The question was added to the claims manager's list."),
], ids=["ticket", "status_update", "manager_question"])
def test_confirming_changes_exactly_one_row(connection, proposal, new_row, message):
    before = everything(connection)
    action_id = save_proposal(connection, proposal, "executive_1")
    result = confirm_action(connection, action_id, "manager_1")  # the one who confirms is responsible
    assert result.saved and result.text == message
    assert everything(connection) - before == {new_row}
    assert state_of(connection, action_id) == "done"


@each_kind
def test_confirming_twice_makes_one_change(connection, proposal):
    action_id = save_proposal(connection, proposal, "manager_1")
    first = confirm_action(connection, action_id, "manager_1")
    after_first = everything(connection)
    second = confirm_action(connection, action_id, "manager_1")
    assert first.saved and not second.saved
    assert "already confirmed" in second.text and first.text in second.text  # it still shows the ticket number
    assert everything(connection) == after_first


def test_many_clicks_at_the_same_moment_make_one_ticket(database_file, connection):
    """Like several open browser tabs: each click has its own connection, and all start together."""
    clicks, start = 6, Barrier(6)

    def click(action_id):
        with closing(connect(database_file)) as own_connection:
            start.wait()
            return confirm_action(own_connection, action_id, "manager_1").saved

    for round_number in range(1, 6):
        action_id = save_proposal(connection, TICKET, "manager_1")
        with ThreadPoolExecutor(clicks) as pool:
            assert sum(pool.map(click, [action_id] * clicks)) == 1
        assert connection.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 4 + round_number


@each_kind
def test_a_cancelled_action_cannot_be_confirmed(connection, proposal):
    before = everything(connection)
    action_id = save_proposal(connection, proposal, "manager_1")
    assert "cancelled" in cancel_action(connection, action_id, "manager_1").text
    result = confirm_action(connection, action_id, "manager_1")
    assert not result.saved and "cancelled" in result.text
    assert everything(connection) == before and state_of(connection, action_id) == "cancelled"


def test_a_confirmed_action_cannot_be_cancelled(connection):
    action_id = save_proposal(connection, STATUS, "manager_1")
    confirm_action(connection, action_id, "manager_1")
    assert "already confirmed" in cancel_action(connection, action_id, "manager_1").text
    assert state_of(connection, action_id) == "done"


def test_an_unknown_action_changes_nothing(connection):
    before = everything(connection)
    result = confirm_action(connection, 999, "manager_1")
    assert not result.saved and "no such action" in result.text
    assert everything(connection) == before


@pytest.mark.parametrize("proposal, last_step", [
    (TICKET, "INSERT ON tickets"), (STATUS, "UPDATE ON claims"), (QUESTION, "INSERT ON manager_questions"),
], ids=["ticket", "status_update", "manager_question"])
def test_if_the_last_step_fails_nothing_is_saved(connection, proposal, last_step):
    """The trigger makes SQLite refuse the last step, as if the disk were full."""
    action_id = save_proposal(connection, proposal, "manager_1")
    before = everything(connection)
    connection.execute(f"CREATE TRIGGER broken BEFORE {last_step} BEGIN SELECT RAISE(ABORT, 'test'); END")
    result = confirm_action(connection, action_id, "manager_1")
    assert not result.saved and "try again" in result.text
    assert everything(connection) == before and state_of(connection, action_id) == "waiting"

    connection.execute("DROP TRIGGER broken")
    assert confirm_action(connection, action_id, "manager_1").saved  # so a second try can work


@pytest.mark.parametrize("meanwhile, part", [
    ("UPDATE claims SET status = 'Rejected' WHERE claim_id = 'CLM-1010'", "CLM-1010 is Rejected now, not Under Review"),
    ("DELETE FROM claim_documents WHERE claim_id = 'CLM-1010' AND document = 'Photo ID'", "Photo ID"),
    ("UPDATE claims SET amount = 100001 WHERE claim_id = 'CLM-1010'", "PAN card copy"),
])
def test_a_claim_that_changed_after_the_preview_is_checked_again(connection, meanwhile, part):
    action_id = save_proposal(connection, STATUS, "manager_1")
    with connection:
        connection.execute(meanwhile)
    before = everything(connection)
    result = confirm_action(connection, action_id, "manager_1")
    assert not result.saved and part in result.text and "Nothing was changed" in result.text
    assert everything(connection) == before


def test_who_when_and_what_are_kept_with_the_change(connection):
    action_id = save_proposal(connection, STATUS, "executive_1")
    confirm_action(connection, action_id, "manager_1")
    row = connection.execute("SELECT * FROM pending_actions WHERE action_id = ?", (action_id,)).fetchone()
    assert (row["claim_id"], row["old_status"], row["new_status"]) == ("CLM-1010", "Under Review", "Approved")
    assert (row["created_by"], row["decided_by"]) == ("executive_1", "manager_1")
    assert row["result"] == "CLM-1010 moved from Under Review to Approved."
    assert row["created_at"][:10] == row["decided_at"][:10] == date.today().isoformat()


def test_a_ticket_can_be_saved_in_every_category(connection):
    """The database has its own list. A category that is missing there would fail only on Confirm."""
    for category in TICKET_CATEGORIES:
        proposal = Proposal("ticket", "CLM-1006", category=category, description="Test")
        assert confirm_action(connection, save_proposal(connection, proposal, "manager_1"), "manager_1").saved, category


def test_the_database_refuses_an_action_for_a_claim_that_does_not_exist(connection):
    with pytest.raises(sqlite3.IntegrityError):
        save_proposal(connection, Proposal("ticket", "CLM-1099", category="Complaint", description="Test"), "manager_1")


def test_ticket_numbers_go_on_after_the_highest(connection):
    """As text, TKT-1000 comes before TKT-504."""
    with connection:
        connection.execute("UPDATE tickets SET ticket_id = 'TKT-1000' WHERE ticket_id = 'TKT-501'")
    for expected in ("TKT-1001", "TKT-1002"):
        assert expected in confirm_action(connection, save_proposal(connection, TICKET, "manager_1"), "manager_1").text


def test_text_that_looks_like_a_command_is_saved_as_text(connection):
    text = "x'); DROP TABLE tickets; --"
    proposal = propose_ticket(connection, "CLM-1006", "Complaint", text).proposal
    confirm_action(connection, save_proposal(connection, proposal, "manager_1"), "manager_1")
    assert connection.execute("SELECT description FROM tickets WHERE ticket_id = 'TKT-505'").fetchone()[0] == text


def test_only_confirm_contains_commands_that_save():
    """The assistant may use every other file in app/actions/, but never confirm.py."""
    for area in ("actions", "assistant"):
        for file in (PROJECT_FOLDER / "app" / area).glob("*.py"):
            code = file.read_text(encoding="utf-8")
            if file.name != "confirm.py":
                assert not re.search(r"\b(INSERT INTO|UPDATE \w+ SET|DELETE FROM|DROP TABLE)\b", code), file.name
            if area == "assistant":
                assert "actions.confirm" not in code, file.name
