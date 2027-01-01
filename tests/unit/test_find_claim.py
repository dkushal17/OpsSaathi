"""Checks what staff see about a claim, and which documents are found to be missing. No AI is used.

Run with: .venv\\Scripts\\python -m pytest tests/unit/test_find_claim.py
Edit here: when you add a sample claim, or when an SOP asks for other documents.
The expected documents were worked out by hand from the SOPs and data/seed/, not from running the code.
"""
import shutil
from contextlib import closing

import pytest

from app.actions.find_claim import (describe_claim, find_claim, find_missing_documents, find_status_meaning,
                                    read_claim_number)
from app.database import connect, prepare_database
from app.ingest.import_sops import import_sops
from app.rules.load_rules import load_rules

OPEN_CLAIMS = [
    ("CLM-1001", ["Repair estimate"]),
    ("CLM-1002", ["Surveyor report"]),           # exactly ₹50,000, and the SOP says "and above"
    ("CLM-1003", []),                            # ₹4,00,000: only the old SOP asks for a second report
    ("CLM-1004", []),                            # exactly ₹5,00,000, and the SOP says "above"
    ("CLM-1005", ["Second surveyor report"]),    # ₹1 more
    ("CLM-1006", []),
    ("CLM-1007", ["FIR copy"]),
    ("CLM-1009", ["Discharge summary"]),
    ("CLM-1010", []),                            # exactly ₹1,00,000, and the SOP says "above" for the PAN card
    ("CLM-1011", ["Medical officer's report"]),  # exactly ₹5,00,000, and the SOP says "and above"
    ("CLM-1012", []),
    ("CLM-1013", ["Medico-legal certificate"]),  # only for accidents
]
FINISHED_CLAIMS = [("CLM-1008", "Settled"), ("CLM-1014", "Rejected"), ("CLM-1015", "Closed")]


@pytest.fixture(scope="module")
def database_file(tmp_path_factory):
    file = tmp_path_factory.mktemp("claims") / "test.db"
    prepare_database(file)
    with closing(connect(file)) as opened:
        import_sops(opened)
        load_rules(opened)
    return file


@pytest.fixture(scope="module")
def connection(database_file):
    with closing(connect(database_file)) as opened:
        opened.execute("PRAGMA query_only = ON")  # looking up a claim must never save anything
        yield opened


@pytest.fixture
def changeable(database_file, tmp_path):
    """A copy of the database, for tests that change something."""
    with closing(connect(shutil.copy(database_file, tmp_path))) as opened:
        yield opened


def listed(text):
    return [line[2:].split(":")[0] for line in text.splitlines() if line.startswith("- ")]


@pytest.mark.parametrize("claim_id, missing", OPEN_CLAIMS)
def test_missing_documents_of_every_open_claim(connection, claim_id, missing):
    assert list(find_missing_documents(connection, find_claim(connection, claim_id)).missing) == missing
    text = describe_claim(connection, claim_id).text
    assert listed(text) == missing
    assert ("No required document is missing." in text) == (missing == [])


def test_the_whole_reply_for_clm_1005(connection):
    result = describe_claim(connection, "CLM-1005")
    assert result.kind == "answer"
    assert result.text == (
        "CLM-1005 is a motor own damage claim of ₹5,00,001.\n"
        "Status: Documents Pending. One or more documents are missing.\n\n"
        "Missing documents:\n"
        "- Second surveyor report: needed for claims above ₹5,00,000\n\n"
        "The SOP also says: The second surveyor report must come from a different surveyor."
    )
    sections = dict.fromkeys((source["document"], source["section"]) for source in result.sources)
    assert list(sections) == [  # three rules quote the second one, and staff see each section once
        ("STS-01 v1.0", "1. What each status means"), ("MOT-01 v2.0", "3. Documents for own damage claims"),
    ]


def test_staff_are_told_not_to_ask_the_customer_for_our_own_report(connection):
    assert "Do not ask the customer for it." in describe_claim(connection, "CLM-1011").text


@pytest.mark.parametrize("claim_id, status", FINISHED_CLAIMS)
def test_a_finished_claim_shows_no_missing_documents(connection, claim_id, status):
    """CLM-1015 was closed because its documents never came. Asking for them now would be wrong."""
    text = describe_claim(connection, claim_id).text
    assert f"Status: {status}." in text
    assert "missing" not in text and listed(text) == []


@pytest.mark.parametrize("status, meaning", [
    ("Registered", "The claim is recorded. Documents have not been checked yet."),
    ("Documents Pending", "One or more documents are missing."),
    ("Under Review", "All documents are received and the claim is being assessed."),
    ("Approved", "The claim is accepted. Payment has not been made yet."),
    ("Settled", "The customer has been paid."),
    ("Rejected", "The claim is refused."),
    ("Closed", "The claim ended because the documents never arrived."),
])
def test_every_status_is_explained_in_the_words_of_the_sop(connection, status, meaning):
    assert find_status_meaning(connection, status)[0] == meaning


@pytest.mark.parametrize("change", ["status = 'outdated'", "access = 'Managers only'"])
def test_a_status_is_explained_only_by_a_current_section_for_all_staff(changeable, change):
    changeable.execute(f"UPDATE sop_sections SET {change} WHERE document = 'STS-01 v1.0'")
    result = describe_claim(changeable, "CLM-1008")
    assert result.text.endswith("\nStatus: Settled.") and result.sources == []


def test_the_customer_is_never_named(connection):
    """This reply is sent to the AI if staff ask a follow-up question."""
    for claim in connection.execute("SELECT * FROM claims").fetchall():
        text = describe_claim(connection, claim["claim_id"]).text
        assert claim["claim_id"] in text
        for private in (claim["customer_name"], claim["phone"], claim["policy_number"]):
            assert private not in text


def test_an_unknown_claim_gets_no_status(connection):
    result = describe_claim(connection, "CLM-1099")
    assert result.kind == "answer" and result.sources == []
    assert result.text == "There is no claim with the number CLM-1099. Please check the number."


def test_without_a_claim_number_it_asks(connection):
    """Ramesh Patil has two claims, so a name can't say which one is meant."""
    result = describe_claim(connection, None)
    assert result.kind == "ask" and "claim number" in result.text


@pytest.mark.parametrize("from_ai, staff_wrote, expected", [
    ("CLM-1005", "What is missing on CLM-1005?", "CLM-1005"),
    ("clm 1005", "whats missing on clm 1005", "CLM-1005"),
    ("CLM-1005", "status of claim 1005", "CLM-1005"),
    ("1005", "CLM1005 status?", "CLM-1005"),
    ("CLM-1001", "What is the status of Ramesh Patil's claim?", None),      # the AI guessed
    ("CLM-1005", "What is missing on CLM-10055?", None),                    # the AI misread it
    ("CLM-1005'; DROP TABLE claims", "CLM-1005'; DROP TABLE claims", None),
    ("CLM", "What is a CLM number?", None),
    ("", "1005", None),
    (None, "1005", None),
    (1005, "claim 1005", "CLM-1005"),                                       # a number instead of text
])
def test_only_a_claim_number_that_staff_wrote_is_used(from_ai, staff_wrote, expected):
    assert read_claim_number(from_ai, staff_wrote) == expected


def test_text_that_looks_like_a_command_finds_nothing(connection):
    for text in ("CLM-1005' OR '1'='1", "CLM-1005'; DROP TABLE claims; --", "%", "CLM-100_"):
        assert find_claim(connection, text) is None
    assert find_claim(connection, "CLM-1005")  # the claims are still there


def test_a_claim_from_before_the_current_sop_is_not_checked(changeable):
    """MOT-01 v2.0 section 1: claims reported before 1 July 2026 stay under version 1.0."""
    for reported, can_check in (("2026-06-30", False), ("2026-07-01", True)):
        changeable.execute("UPDATE claims SET event_date = '2026-06-29', reported_date = ? WHERE claim_id = 'CLM-1005'",
                           (reported,))
        text = describe_claim(changeable, "CLM-1005").text
        assert (listed(text) == ["Second surveyor report"]) == can_check
        assert ("MOT-01 v2.0 started on 1 July 2026" in text and "ask your claims manager" in text) == (not can_check)
        assert "Status: Documents Pending." in text


def test_without_approved_rules_it_never_says_that_nothing_is_missing(changeable):
    changeable.execute("DELETE FROM rules")
    text = describe_claim(changeable, "CLM-1005").text
    assert "I can't check the documents" in text
    assert "No required document is missing" not in text


def test_a_document_counts_as_received_in_capital_or_small_letters(changeable):
    changeable.execute("INSERT INTO claim_documents VALUES ('CLM-1005', 'second surveyor REPORT')")
    assert "No required document is missing." in describe_claim(changeable, "CLM-1005").text
