"""Checks what is allowed before staff can confirm: status changes, tickets and the preview. No AI is used.

Run with: .venv\\Scripts\\python -m pytest tests/unit/test_propose.py
Edit here: when you add a ticket category, or allow or block a status change.
The expected results come from STS-01 and data/seed/, not from running the code.
"""
import shutil
from contextlib import closing

import pytest

from app.actions.find_claim import find_section
from app.actions.propose import (CLOSE_AFTER, MANAGERS_ONLY, TICKET_CATEGORIES, Proposal, propose_question,
                                 propose_status_update, propose_ticket, write_preview)
from app.actions.status_rules import ALLOWED_CHANGES
from app.database import connect, prepare_database
from app.ingest.import_sops import import_sops
from app.rules.load_rules import load_rules

NOT_PAID = "The claim was approved, but the customer has not been paid."
STATUS = Proposal("status_update", "CLM-1010", old_status="Under Review", new_status="Approved")
QUESTION = Proposal("manager_question", description="Who can approve a claim of ₹10,00,000?")


@pytest.fixture(scope="module")
def prepared_file(tmp_path_factory):
    file = tmp_path_factory.mktemp("propose") / "test.db"
    prepare_database(file)
    with closing(connect(file)) as opened:
        import_sops(opened)
        load_rules(opened)
    return file


@pytest.fixture(scope="module")
def read_only(prepared_file):
    """Checking a request and writing a preview must never save anything."""
    with closing(connect(prepared_file)) as opened:
        opened.execute("PRAGMA query_only = ON")
        yield opened


@pytest.fixture
def connection(prepared_file, tmp_path):
    """A copy of the database, for tests that change something."""
    with closing(connect(shutil.copy(prepared_file, tmp_path / "copy.db"))) as opened:
        yield opened


# --- The code must say the same as the SOP ---

def read_sop_lines(connection, title, first, second):
    """Turn "From: Approved | Can move to: Settled" into {"Approved": "Settled"}."""
    lines = find_section(connection, title)["text"].splitlines()
    return dict(line.removeprefix(first).split(second) for line in lines if line.startswith(first))


def read_allowed_changes(connection):
    lines = read_sop_lines(connection, "Allowed status changes", "From: ", " | Can move to: ")
    return {old: [] if new.startswith("None") else new.split(", ") for old, new in lines.items()}


def test_allowed_changes_are_the_ones_in_the_sop(read_only):
    assert ALLOWED_CHANGES == read_allowed_changes(read_only)


def test_ticket_categories_are_the_ones_in_the_sop(read_only):
    in_sop = read_sop_lines(read_only, "When to raise a ticket", "Ticket category: ", " | Use it when: ")
    assert list(TICKET_CATEGORIES) == list(in_sop)


def test_sentences_quoted_in_a_preview_are_in_the_sop(read_only):
    assert MANAGERS_ONLY in find_section(read_only, "Who can change a status")["text"]
    assert CLOSE_AFTER in find_section(read_only, "Reminders for missing documents")["text"]


# --- Status changes: what is allowed ---

def test_all_49_status_pairs_follow_the_sop(connection):
    """CLM-1004 has every document, so here only the status decides."""
    in_sop = read_allowed_changes(connection)
    assert len(in_sop) == 7
    for old in in_sop:
        connection.execute("UPDATE claims SET status = ? WHERE claim_id = 'CLM-1004'", (old,))
        for new in in_sop:
            result = propose_status_update(connection, "CLM-1004", new)
            assert result.kind == ("propose" if new in in_sop[old] else "blocked"), f"{old} to {new}: {result.text}"


@pytest.mark.parametrize("claim_id, new_status, kind, parts", [
    ("CLM-1010", "Approved", "propose", ["CLM-1010", "from Under Review to Approved", "confirm", "Nothing is saved yet"]),
    ("CLM-1001", "Documents Pending", "propose", ["from Registered to Documents Pending"]),
    ("CLM-1005", "Closed", "propose", ["from Documents Pending to Closed"]),
    ("CLM-1008", "Under Review", "blocked", ["can't", "Settled", "final"]),
    ("CLM-1001", "Approved", "blocked", ["can't", "Registered", "Documents Pending, Under Review"]),
    ("CLM-1001", "Under Review", "blocked", ["can't", "Repair estimate"]),         # allowed by the table, but not complete
    ("CLM-1005", "Under Review", "blocked", ["can't", "Second surveyor report"]),
    ("CLM-1010", "Under Review", "blocked", ["already Under Review"]),
    ("CLM-1099", "Approved", "blocked", ["There is no claim with the number CLM-1099"]),
    (None, "Approved", "ask", ["claim number"]),
    ("CLM-1010", None, "ask", ["Which status", "Under Review"]),
    ("CLM-1010", "Paid", "ask", ["Which status"]),
    ("CLM-1010", ["Approved"], "ask", ["Which status"]),
])
def test_status_changes(read_only, claim_id, new_status, kind, parts):
    result = propose_status_update(read_only, claim_id, new_status)
    assert result.kind == kind
    assert [part for part in parts if part not in result.text] == []
    assert (result.proposal is not None) == (kind == "propose")


def test_a_blocked_status_change_names_the_sop_sections_that_block_it(read_only):
    def cited(claim_id, new_status):
        result = propose_status_update(read_only, claim_id, new_status)
        return {(source["document"], source["section"]) for source in result.sources}
    assert cited("CLM-1008", "Under Review") == {("STS-01 v1.0", "2. Allowed status changes")}
    assert cited("CLM-1001", "Under Review") == {
        ("STS-01 v1.0", "1. What each status means"), ("MOT-01 v2.0", "3. Documents for own damage claims")}


def test_the_reason_is_complete_even_if_the_sop_no_longer_explains_the_status(connection):
    connection.execute("UPDATE sop_sections SET status = 'outdated' WHERE section LIKE '%What each status means'")
    text = propose_status_update(connection, "CLM-1001", "Under Review").text
    assert text == "CLM-1001 can't move to Under Review yet. Missing: Repair estimate."


@pytest.mark.parametrize("new_status", ["Under Review", "Approved"])
def test_if_documents_cannot_be_checked_the_change_is_blocked(connection, new_status):
    connection.execute("UPDATE claims SET status = ? WHERE claim_id = 'CLM-1004'",
                       ("Registered" if new_status == "Under Review" else "Under Review",))
    assert propose_status_update(connection, "CLM-1004", new_status).kind == "propose"
    connection.execute("DELETE FROM rules")
    result = propose_status_update(connection, "CLM-1004", new_status)
    assert result.kind == "blocked" and "can't be checked" in result.text


# --- Tickets: what is allowed ---

@pytest.mark.parametrize("claim_id, category, description, kind, part", [
    ("CLM-1006", "Payment issue", NOT_PAID, "propose", "Payment issue"),
    (None, "Complaint", "The caller waited 40 minutes.", "propose", "without a claim number"),
    ("CLM-1006", "Complaint", "  Two\n lines  ", "propose", '"Two lines"'),
    ("CLM-1099", "Complaint", "Rude reply on the phone.", "blocked", "There is no claim with the number CLM-1099"),
    ("CLM-1006", "Refund", NOT_PAID, "ask", "Document query, Late claim review, Payment issue, Complaint, Appeal"),
    ("CLM-1006", None, NOT_PAID, "ask", "category"),
    ("CLM-1006", ["Complaint"], NOT_PAID, "ask", "category"),
    ("CLM-1006", "Complaint", " ", "ask", "one or two sentences"),
    ("CLM-1006", "Complaint", None, "ask", "one or two sentences"),
    ("CLM-1006", "Complaint", "x" * 301, "ask", "one or two sentences"),
])
def test_tickets(read_only, claim_id, category, description, kind, part):
    result = propose_ticket(read_only, claim_id, category, description)
    assert result.kind == kind and part in result.text
    assert (result.proposal is not None) == (kind == "propose")
    if kind == "propose":
        assert "confirm" in result.text and "Nothing is saved yet" in result.text
        assert [(s["document"], s["section"]) for s in result.sources] == [("STS-01 v1.0", "5. When to raise a ticket")]


# --- The preview ---

def test_only_the_preview_shows_the_customer(read_only):
    """The chat text can be sent to the AI again. The preview can't, and there the name helps to spot a wrong claim."""
    for result, name, amount in ((propose_status_update(read_only, "CLM-1010", "Approved"), "Meena Iyer", "₹1,00,000"),
                                 (propose_ticket(read_only, "CLM-1006", "Payment issue", NOT_PAID), "Anil Deshmukh", "₹7,50,000")):
        preview = write_preview(read_only, result.proposal)
        assert name in preview and amount in preview
        assert name not in result.text


def test_the_preview_of_a_status_change(read_only):
    preview = write_preview(read_only, STATUS)
    assert "Under Review" in preview and "New status: Approved" in preview
    assert "No required document is missing." in preview and MANAGERS_ONLY in preview
    assert CLOSE_AFTER not in preview
    closing_it = write_preview(read_only, propose_status_update(read_only, "CLM-1005", "Closed").proposal)
    assert CLOSE_AFTER in closing_it and "Second surveyor report" in closing_it


@pytest.mark.parametrize("claim_id, category, warning", [
    ("CLM-1006", "Payment issue", None),
    ("CLM-1007", "Document query", "already has an open ticket in this category: TKT-501"),
    ("CLM-1007", "Complaint", None),                                       # TKT-501 is in another category
    ("CLM-1014", "Late claim review", None),                               # TKT-502 is closed
    ("CLM-1014", "Appeal", "already has an open ticket in this category: TKT-503"),
    ("CLM-1005", "Appeal", "for a claim that is Rejected. This one is Documents Pending"),
    ("CLM-1008", "Payment issue", "for a claim that is Approved. This one is Settled"),
    (None, "Complaint", "no claim number was given"),
])
def test_the_preview_of_a_ticket_warns_if_something_looks_wrong(read_only, claim_id, category, warning):
    preview = write_preview(read_only, propose_ticket(read_only, claim_id, category, "Please check this.").proposal)
    assert category in preview and "Please check this." in preview
    assert ("Note:" in preview) == (warning is not None)
    assert (warning or "") in preview


def test_a_question_for_the_manager_is_shown_as_staff_wrote_it(read_only):
    proposal = propose_question("  Who can approve\n a claim of ₹10,00,000? ")
    assert proposal == QUESTION
    assert QUESTION.description in write_preview(read_only, proposal)
