"""Checks that only correct, approved rules reach the database.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you add a check, a new kind of rule, or an SOP section with limits (SECTIONS).
"""
import csv
import re
from contextlib import closing

import pytest

from app.config import RULES_FILE
from app.database import connect, prepare_database, read_csv
from app.ingest.import_sops import import_sops
from app.rules.check_rules import split_list
from app.rules.load_rules import load_rules, review_rules


@pytest.fixture(scope="module")
def database_file(tmp_path_factory):
    """Importing the SOPs takes about a second, so these tests share one database."""
    file = tmp_path_factory.mktemp("rules") / "test.db"
    prepare_database(file)
    with closing(connect(file)) as connection:
        import_sops(connection)
    return file


@pytest.fixture
def connection(database_file):
    with closing(connect(database_file)) as opened:
        yield opened


@pytest.fixture
def write_rules(tmp_path):
    """Copy the real rules as drafts, with changes: write_rules(R02={"amount": "500000"})."""
    def write(**changes):
        rules = [{**rule, "status": "draft", **changes.get(rule["rule_id"], {})} for rule in read_csv(RULES_FILE)]
        file = tmp_path / "rules.csv"
        with open(file, "w", encoding="utf-8", newline="") as opened:
            writer = csv.DictWriter(opened, rules[0].keys())
            writer.writeheader()
            writer.writerows(rules)
        return file
    return write


def problems_of(connection, file, rule_id):
    return " ".join(next(problems for rule, problems in review_rules(connection, file) if rule["rule_id"] == rule_id))


def saved_rule_ids(connection):
    return [row["rule_id"] for row in connection.execute("SELECT rule_id FROM rules ORDER BY rule_id")]


def test_every_rule_in_the_file_passes_the_checks(connection):
    reviewed = review_rules(connection)
    assert len(reviewed) == 10
    assert {rule["rule_id"]: problems for rule, problems in reviewed if problems} == {}


def test_only_approved_rules_are_loaded(connection, write_rules):
    file = write_rules(R03={"status": "approved"})
    assert load_rules(connection, file) == 1
    assert load_rules(connection, file) == 1  # loading again must not add it twice
    assert saved_rule_ids(connection) == ["R03"]


@pytest.mark.parametrize("rule_id, change, expected_problem", [
    ("R02", {"quote": "All claims need a surveyor report"}, "quote is not in the SOP"),
    ("R02", {"source_document": "MOT-01 v1.0"}, "MOT-01 v1.0 is outdated"),
    ("R02", {"source_section": "9. Missing"}, "no such section"),
    ("R02", {"amount": "500000"}, "the quote says [50000]"),
    ("R01", {"required_documents": "Claim form; Passport"}, "\"Passport\" is not in the quote"),
    ("R09", {"report_within_days": "7"}, "\"within 7 days\" is not in the quote"),
    ("R03", {"comparison": "at_least"}, "the quote means above"),
    ("R07", {"comparison": "above"}, "the quote means at_least"),
    ("R03", {"required_documents": "Surveyor report"}, "clashes with R02"),
    ("R10", {"claim_types": "motor_theft"}, "clashes with R09"),
    ("R04", {"claim_types": "travel"}, "unknown claim type"),
    ("R04", {"status": "aproved"}, "status must be draft or approved"),
    ("R03", {"amount": "5,00,000"}, "plain numbers"),
])
def test_each_mistake_is_found(connection, write_rules, rule_id, change, expected_problem):
    assert expected_problem in problems_of(connection, write_rules(**{rule_id: change}), rule_id)


def test_one_bad_approved_rule_leaves_no_rules(connection, write_rules):
    assert load_rules(connection, write_rules(R02={"status": "approved"})) == 1
    file = write_rules(R02={"status": "approved"}, R03={"status": "approved", "amount": "300000"})
    with pytest.raises(ValueError, match="R03"):
        load_rules(connection, file)
    assert saved_rule_ids(connection) == []


# From here on: the opposite direction. check_rules.py starts from a rule and looks for it in the
# SOP. These tests start from the SOP and check that the rules give everything it asks for.

MOTOR, HEALTH = "MOT-01 v2.0", "HLT-01 v1.0"
SECTIONS = {
    "motor_own_damage": [(MOTOR, "2. Time to report a claim"), (MOTOR, "3. Documents for own damage claims")],
    "motor_theft": [(MOTOR, "2. Time to report a claim"), (MOTOR, "4. Documents for theft claims")],
    "health_illness": [(HEALTH, "2. Time to report a claim"), (HEALTH, "3. Documents by claim amount")],
    "health_accident": [(HEALTH, "2. Time to report a claim"), (HEALTH, "3. Documents by claim amount"),
                        (HEALTH, "4. Extra document for accidents")],
}
# Just below, exactly at and just above every limit.
AMOUNTS = [limit + step for limit in (50_000, 100_000, 500_000) for step in (-1, 0, 1)]


def needs_in_sop(text, amount):
    """Read what one SOP section asks for at this amount, without using any rule."""
    needs = set()
    for line in text.splitlines():
        if line.startswith("- "):
            needs.add(line[2:])
        elif " | Documents needed: " in line:
            condition, documents = line.split(" | Documents needed: ")
            limit = int(re.sub(r"\D", "", condition) or 0)
            if amount > limit or (amount == limit and "and above" in condition):
                names = documents.replace("All of the above, and ", "").split(", ")
                needs.update(re.sub(r"^an? ", "", name) for name in names)
        else:
            needs.update(re.findall(r"needs an? (.+?) from", line))
            needs.update(re.findall(r"within \d+ days", line))
    return {need.lower() for need in needs}


def needs_in_rules(rules, claim_type, amount):
    """Collect what the rules ask for at this amount."""
    needs = set()
    for rule in rules:
        limit = int(rule["amount"] or 0)
        applies = amount > limit or (amount == limit and rule["comparison"] == "at_least")
        if claim_type in split_list(rule["claim_types"]) and applies:
            needs.update(split_list(rule["required_documents"]))
            if rule["report_within_days"]:
                needs.add(f"within {rule['report_within_days']} days")
    return {need.lower() for need in needs}


def find_differences(connection, rules):
    rows = connection.execute("SELECT document, section, text FROM sop_sections")
    texts = {(row["document"], row["section"]): row["text"] for row in rows}
    differences = []
    for claim_type, sections in SECTIONS.items():
        for amount in AMOUNTS:
            in_sop = set().union(*(needs_in_sop(texts[section], amount) for section in sections))
            in_rules = needs_in_rules(rules, claim_type, amount)
            if in_sop != in_rules:
                differences.append((claim_type, amount, in_sop ^ in_rules))
    return differences


def test_rules_give_everything_the_sops_ask_for(connection):
    assert find_differences(connection, read_csv(RULES_FILE)) == []


@pytest.mark.parametrize("rule_id, change", [
    ("R01", {"required_documents": "Claim form; RC copy; Driving licence copy"}),
    ("R08", {"claim_types": "health_illness"}),
    ("R09", {"claim_types": "motor_own_damage"}),
], ids=["document left out", "wrong claim type", "time limit missing for theft"])
def test_mistakes_the_automatic_checks_miss_are_found_here(connection, write_rules, rule_id, change):
    file = write_rules(**{rule_id: change})
    assert problems_of(connection, file, rule_id) == ""  # check_rules.py sees nothing wrong
    assert find_differences(connection, read_csv(file)) != []
