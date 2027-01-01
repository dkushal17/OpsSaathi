"""Looks up one claim and works out which documents are still missing. It only reads, and uses no AI.

Used by: app/assistant/run_tools.py and tools.py; app/actions/propose.py and confirm.py; you, with the command below.
Edit here: what staff see about a claim, or how missing documents are found.
To change which documents a claim needs, edit data/rules.csv instead.

Look up a claim: .venv\\Scripts\\python -m app.actions.find_claim CLM-1005
"""
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date

from app.actions.status_rules import is_final
from app.database import connect
from app.rules.apply_rules import (ASK_MANAGER, RuleAnswer, find_rules, find_sop_notes, is_needed, limit_in_words,
                                   list_sources, long_date, rupees)
from app.rules.check_rules import split_list

ASK_CLAIM_NUMBER = ("Please tell me the claim number. It starts with CLM. A name is not enough, "
                    "because one customer can have two claims.")


@dataclass
class DocumentCheck:
    """If problem is not empty, the documents could not be checked. Never read that as "nothing is missing"."""
    missing: dict[str, str] = field(default_factory=dict)  # document name -> when it is needed
    notes: list[str] = field(default_factory=list)         # what the SOP says about the missing ones
    sources: list[dict] = field(default_factory=list)      # each has a document, section and quote
    problem: str = ""


def describe_claim(connection: sqlite3.Connection, claim_id: str | None) -> RuleAnswer:
    """What staff see about one claim: its status, and what is missing.

    The customer's name and phone number are left out on purpose. If staff ask a follow-up question,
    earlier replies are sent to the AI too.
    """
    if not claim_id:
        return RuleAnswer("ask", ASK_CLAIM_NUMBER)
    claim = find_claim(connection, claim_id)
    if claim is None:
        return RuleAnswer("answer", no_such_claim(claim_id))
    meaning, sources = find_status_meaning(connection, claim["status"])
    text = (f"{claim_id} is a {claim['claim_type'].replace('_', ' ')} claim of {rupees(claim['amount'])}.\n"
            f"Status: {claim['status']}. {meaning}").strip()
    if not is_final(claim["status"]):  # otherwise nobody waits for documents any more
        check = find_missing_documents(connection, claim)
        text += f"\n\n{describe_documents(check)}"
        sources = sources + check.sources
    return RuleAnswer("answer", text, sources)


def find_claim(connection: sqlite3.Connection, claim_id: str) -> dict | None:
    """The ? keeps the number apart from the command, so that no text can change what the database does."""
    row = connection.execute("SELECT * FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
    return dict(row) if row else None


def no_such_claim(claim_id: str) -> str:
    return f"There is no claim with the number {claim_id}. Please check the number."


def find_missing_documents(connection: sqlite3.Connection, claim: dict) -> DocumentCheck:
    """What the approved rules ask for, minus what was received."""
    rules = [rule for rule in find_rules(connection, claim["claim_type"]) if rule["required_documents"]]
    if not rules:
        return DocumentCheck(problem="The approved rules are missing or don't match the current SOPs.")
    newest = max(rules, key=lambda rule: rule["effective_date"])
    if claim["reported_date"] < newest["effective_date"]:  # an older SOP applies, and it has no approved rules
        started = long_date(date.fromisoformat(newest["effective_date"]))
        return DocumentCheck(problem=f"{newest['source_document']} started on {started}, and this claim was "
                                     "reported before that.")
    rows = connection.execute("SELECT document FROM claim_documents WHERE claim_id = ?", (claim["claim_id"],))
    received = {row["document"].lower() for row in rows}
    missing = {name: limit_in_words(rule) for rule in rules if is_needed(rule, claim["amount"])
               for name in split_list(rule["required_documents"]) if name.lower() not in received}
    notes = [note for name in missing for note in find_sop_notes(rules, name)]
    return DocumentCheck(missing, list(dict.fromkeys(notes)), list_sources(rules))


def describe_documents(check: DocumentCheck) -> str:
    """Say what is missing, or why that could not be checked."""
    if check.problem:
        return f"I can't check the documents. {check.problem} {ASK_MANAGER}"
    if not check.missing:
        return "No required document is missing."
    text = "\n".join(["Missing documents:", *(f"- {name}: needed for {limit}" for name, limit in check.missing.items())])
    # Without this, staff could ask the customer for a report that we prepare ourselves (CLM-1011).
    return text + (f"\n\nThe SOP also says: {' '.join(check.notes)}" if check.notes else "")


def find_status_meaning(connection: sqlite3.Connection, status: str) -> tuple[str, list[dict]]:
    """What the SOP says a status means, word for word, and where. Both are empty if it is not found."""
    section = find_section(connection, "What each status means")
    start = f"Status: {status} | Meaning: "
    for line in section["text"].splitlines() if section else []:
        if line.startswith(start):
            return line.removeprefix(start), [
                {"document": section["document"], "section": section["section"], "quote": line}]
    return "", []


def find_section(connection: sqlite3.Connection, title: str) -> dict | None:
    """The current SOP section with this title, whatever its number. None if it is not found."""
    row = connection.execute(
        """SELECT document, section, text FROM sop_sections
           WHERE section LIKE ? AND status = 'current' AND access = 'All staff'""", (f"%. {title}",)
    ).fetchone()
    return dict(row) if row else None


def read_claim_number(text: str | None, staff_text: str) -> str | None:
    """Write "clm 1005" or "1005" the way the database does: CLM-1005.

    None if it is not a claim number, or if staff never wrote that number. Then the AI made it up.
    """
    number = re.fullmatch(r"(?:CLM)?[\s-]*(\d+)", str(text or "").strip(), re.IGNORECASE)
    if number is None or number[1] not in re.findall(r"\d+", staff_text):
        return None
    return f"CLM-{number[1]}"


def find_claim_numbers(text: str) -> list[str]:
    """Every claim number in a text, each once, such as ["CLM-1005", "CLM-1006"]."""
    return list(dict.fromkeys(f"CLM-{digits}" for digits in re.findall(r"CLM[\s-]*(\d+)", text, re.IGNORECASE)))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    typed = " ".join(sys.argv[1:])
    with closing(connect()) as opened:
        result = describe_claim(opened, read_claim_number(typed, typed))
    print(result.text)
    for source in dict.fromkeys(f"{source['document']}, {source['section']}" for source in result.sources):
        print(f"  Source: {source}")
