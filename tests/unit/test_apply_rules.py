"""Checks that exact limits are decided correctly, without any AI.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when a limit in the SOPs changes, or you add a claim type or document.
The expected results come from the SOPs, not from running the code.
"""
from contextlib import closing
from datetime import date

import pytest

from app.database import connect, prepare_database
from app.ingest.import_sops import import_sops
from app.rules.apply_rules import check_documents, check_reporting_time, rupees
from app.rules.load_rules import load_rules

MOTOR, THEFT = ["motor_own_damage"], ["motor_theft"]
ILLNESS, ACCIDENT = ["health_illness"], ["health_accident"]
HEALTH = ILLNESS + ACCIDENT  # the person said only "health claim"


@pytest.fixture(scope="module")
def connection(tmp_path_factory):
    """These tests only read, so they share one database."""
    file = tmp_path_factory.mktemp("apply") / "test.db"
    prepare_database(file)
    with closing(connect(file)) as opened:
        import_sops(opened)
        load_rules(opened)
        yield opened


@pytest.mark.parametrize("claim_types, amount, document, expected", [
    (MOTOR, 499_999, "Second surveyor report", "No"),
    (MOTOR, 500_000, "Second surveyor report", "No"),    # the SOP says "above"
    (MOTOR, 500_001, "Second surveyor report", "Yes"),   # CLM-1005
    (MOTOR, 49_999, "Surveyor report", "No"),
    (MOTOR, 50_000, "Surveyor report", "Yes"),           # the SOP says "and above"
    (HEALTH, 100_000, "PAN card copy", "No"),
    (HEALTH, 100_001, "PAN card copy", "Yes"),
    (HEALTH, 499_999, "Medical officer's report", "No"),
    (HEALTH, 500_000, "Medical officer's report", "Yes"),
    (THEFT, None, "FIR copy", "Yes"),
    (THEFT, 900_000, "Surveyor report", "No"),           # only for own damage
])
def test_one_document_at_and_around_each_limit(connection, claim_types, amount, document, expected):
    result = check_documents(connection, claim_types, amount, document)
    assert result.kind == "answer"
    assert result.text.startswith(expected)
    assert result.sources


def listed(text):
    return {line[2:] for line in text.splitlines() if line.startswith("- ")}


def test_full_list_for_an_amount(connection):
    result = check_documents(connection, ACCIDENT, 600_000)
    assert listed(result.text) == {
        "Claim form", "Discharge summary", "Original bills", "Photo ID",
        "PAN card copy", "Medical officer's report", "Medico-legal certificate",
    }
    assert "health accident claim of ₹6,00,000" in result.text  # a misread amount must be visible
    assert {source["section"] for source in result.sources} == {
        "3. Documents by claim amount", "4. Extra document for accidents",
    }


def test_exactly_5_lakh_lists_what_is_not_needed(connection):
    text = check_documents(connection, MOTOR, 500_000).text
    assert listed(text) == {"Claim form", "RC copy", "Driving licence copy", "Repair estimate", "Surveyor report"}
    assert "Not needed: Second surveyor report (only for claims above ₹5,00,000)" in text


def test_without_an_amount_every_limit_is_listed(connection):
    text = check_documents(connection, MOTOR).text
    assert "claims of ₹50,000 and above: Surveyor report" in text
    assert "claims above ₹5,00,000: Second surveyor report" in text
    depends = check_documents(connection, MOTOR, document="Second surveyor report").text
    assert "depends on the amount" in depends


def test_health_claim_of_unknown_type_shows_the_difference(connection):
    same = check_documents(connection, HEALTH, 100_000, "PAN card copy").text
    assert same.count("No, it is not needed for a health claim") == 1  # the same for both, so said once
    different = check_documents(connection, HEALTH, 100_000, "Medico-legal certificate").text
    assert "for a health illness claim" in different and "every health accident claim" in different


@pytest.mark.parametrize("claim_types, event, reported, expected", [
    (MOTOR, date(2026, 12, 10), date(2026, 12, 13), "in time"),  # day 3 of 3
    (MOTOR, date(2026, 12, 10), date(2026, 12, 14), "late"),     # day 4 of 3
    (THEFT, date(2026, 12, 10), date(2026, 12, 14), "late"),
    (HEALTH, date(2026, 12, 1), date(2026, 12, 16), "in time"),  # day 15 of 15
    (HEALTH, date(2026, 12, 1), date(2026, 12, 17), "late"),
    (MOTOR, date(2026, 12, 30), date(2027, 1, 2), "in time"),    # across a new year
])
def test_reporting_time(connection, claim_types, event, reported, expected):
    result = check_reporting_time(connection, claim_types, event, reported)
    assert result.kind == "answer"
    assert f"claim is {expected}." in result.text
    assert result.sources[0]["section"] == "2. Time to report a claim"


def test_one_day_is_not_written_as_1_days(connection):
    assert "1 day later" in check_reporting_time(connection, MOTOR, date(2026, 12, 10), date(2026, 12, 11)).text


def test_missing_details_are_asked_for(connection):
    assert "claim type" in check_documents(connection, []).text
    question = check_reporting_time(connection, MOTOR)
    assert question.kind == "ask"
    assert "date of the accident" in question.text and "reported" in question.text
    assert "limit for a motor own damage claim is 3 days" in question.text and question.sources
    assert "health claim is 15 days" in check_reporting_time(connection, HEALTH).text
    assert check_reporting_time(connection, MOTOR, date(2026, 12, 10), date(2026, 12, 9)).kind == "ask"


def test_claims_from_before_the_current_sop_are_not_judged(connection):
    # MOT-01 v2.0 started on 1 July 2026. Before that, the limit was 7 days, not 3.
    result = check_reporting_time(connection, MOTOR, date(2026, 6, 25), date(2026, 6, 30))
    assert result.kind == "cannot_check"
    assert check_reporting_time(connection, MOTOR, date(2026, 6, 28), date(2026, 7, 1)).kind == "answer"


def test_without_rules_nothing_is_guessed(tmp_path):
    prepare_database(tmp_path / "empty.db")
    with closing(connect(tmp_path / "empty.db")) as empty:
        assert check_documents(empty, MOTOR, 500_001).kind == "cannot_check"
        assert check_reporting_time(empty, MOTOR, date(2026, 12, 10), date(2026, 12, 11)).kind == "cannot_check"


def test_a_rule_without_its_sop_section_stops_the_check(tmp_path):
    prepare_database(tmp_path / "test.db")
    with closing(connect(tmp_path / "test.db")) as changed:
        import_sops(changed)
        load_rules(changed)
        changed.execute("UPDATE sop_sections SET section = '3. New name' WHERE section LIKE '3. Documents for own%'")
        # Without this, CLM-1005 would seem to need no documents.
        assert check_documents(changed, MOTOR, 500_001).kind == "cannot_check"
        assert check_documents(changed, THEFT).kind == "answer"  # other claim types still work


def test_unknown_document_names_are_not_invented(connection):
    result = check_documents(connection, MOTOR, 500_001, "Passport {copy}")
    assert result.text.startswith('No. The SOP does not list "Passport {copy}" for a motor own damage claim')


def test_unknown_claim_type_is_refused(connection):
    with pytest.raises(ValueError, match="travel"):
        check_documents(connection, ["travel"], 1000)


@pytest.mark.parametrize("amount, text", [
    (500, "₹500"), (1000, "₹1,000"), (50_000, "₹50,000"), (500_001, "₹5,00,001"), (12_345_678, "₹1,23,45,678"),
])
def test_rupees_are_written_the_indian_way(amount, text):
    assert rupees(amount) == text
