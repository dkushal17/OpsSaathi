"""Checks every rule in data/rules.csv and loads only the approved ones into the database.

Used by: you, to review and approve rules. The app will also call it at startup (Stage 3).
Edit here: what is shown for review, or when loading must stop.

To approve a rule: compare it with its quote, then change draft to approved in data/rules.csv.
Run with: .venv\\Scripts\\python -m app.rules.load_rules
Run it again after every SOP import, because an SOP change can make a rule wrong.
"""
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from app.config import RULES_FILE
from app.database import connect, prepare_database, read_csv
from app.rules.check_rules import check_rule, find_clashes


def review_rules(connection: sqlite3.Connection, file: Path = RULES_FILE) -> list[tuple[dict, list[str]]]:
    """Return every rule, drafts included, with the problems found in it."""
    rows = connection.execute("SELECT * FROM sop_sections").fetchall()
    sections = {(row["document"], row["section"]): dict(row) for row in rows}
    rules = read_csv(file)
    clashes = find_clashes(rules)
    return [(rule, check_rule(rule, sections) + clashes.get(rule["rule_id"], [])) for rule in rules]


def load_rules(connection: sqlite3.Connection, file: Path = RULES_FILE) -> int:
    """Load the approved rules and return how many. One bad approved rule stops everything."""
    # Clear the old rules first. If loading then fails, the app has no rule instead of an old one.
    with connection:
        connection.execute("DELETE FROM rules")
    approved = [(rule, problems) for rule, problems in review_rules(connection, file) if rule["status"] == "approved"]
    bad = [f"{rule['rule_id']}: {'; '.join(problems)}" for rule, problems in approved if problems]
    if bad:
        raise ValueError("No rules were loaded. Fix these approved rules:\n" + "\n".join(bad))
    with connection:
        connection.executemany(
            """INSERT INTO rules VALUES (:rule_id, :claim_types, :comparison, :amount,
               :required_documents, :report_within_days, :source_document, :source_section, :quote)""",
            [rule for rule, _ in approved],
        )
    return len(approved)


def describe(rule: dict) -> str:
    """Write a rule in plain words, for a person to compare with the SOP."""
    limit = {"any": "any amount", "above": "above", "at_least": "at least"}.get(rule["comparison"], "?")
    amount = f" {rule['amount']}" if rule["amount"] else ""
    days = f"report within {rule['report_within_days']} days"
    return f"{rule['claim_types']}, {limit}{amount} -> {rule['required_documents'] or days}"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # so that the rupee sign can always be printed
    prepare_database()
    with closing(connect()) as connection:
        for rule, problems in review_rules(connection):
            print(f"{rule['rule_id']} | {rule['status']} | checks: {'; '.join(problems) or 'passed'}")
            print(f"   Rule: {describe(rule)}")
            print(f"   SOP:  {rule['quote']}")
            print(f"         ({rule['source_document']}, {rule['source_section']})\n")
        print(f"{load_rules(connection)} approved rules loaded")
