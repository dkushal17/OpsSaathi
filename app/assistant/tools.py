"""The tools the AI can choose from. All of them only read.

Used by: app/assistant/answer.py.
Edit here: to add a tool, or to change the details the AI must give for one.

The AI only names a tool and its details. Code runs it, and treats the details as unchecked input.
"""
import sqlite3
from datetime import date

from app.assistant.check_answer import mentions_amount, mentions_time, numbers_in
from app.rules.apply_rules import RuleAnswer, check_documents, check_reporting_time
from app.rules.check_rules import CLAIM_TYPES, split_list

RULES_SAY = "Please compare the amount with the approved limits:"

CLAIM_TYPES_FIELD = {"type": "array", "items": {"type": "string", "enum": sorted(CLAIM_TYPES)}}
DATE_FIELD = {"type": "string", "description": "Written as 2026-12-31. Leave out if not given"}


def list_tools(connection: sqlite3.Connection) -> list[dict]:
    """Describe the tools for the AI. The document names come from the approved rules."""
    return [
        describe("search_sops", "Find SOP sections about a question.", {
            "query": {"type": "string", "description": "The full question, clear without the earlier messages"},
            "topic": {"type": "string", "enum": ["claims work", "something else"],
                      "description": "Claims work includes customers, documents, payments, tickets and time limits"},
        }, required=["query", "topic"]),
        describe("get_claim_requirements", "Which documents a claim needs, from the approved rules.", {
            "claim_types": CLAIM_TYPES_FIELD,
            "amount": {"type": "integer", "description": "Claim amount in rupees. Leave out if not given"},
            "document": {"type": "string", "enum": list_document_names(connection),
                         "description": "Only if staff ask about one document"},
        }),
        describe("check_reporting_time", "Was one claim reported in time? From the approved rules.", {
            "claim_types": CLAIM_TYPES_FIELD,
            "event_date": {**DATE_FIELD, "description": "Accident, theft or discharge date. " + DATE_FIELD["description"]},
            "reported_date": DATE_FIELD,
        }),
    ]


def describe(name: str, description: str, details: dict, required: list[str] | None = None) -> dict:
    """Put one tool in the layout that Gemini expects."""
    parameters = {"type": "object", "properties": details, "required": required or []}
    return {"type": "function", "name": name, "description": description, "parameters": parameters}


def run_limit_tool(connection: sqlite3.Connection, name: str, details: dict, staff_text: str) -> RuleAnswer:
    """Run one of the two tools that use the approved rules."""
    claim_types = [item for item in details.get("claim_types") or [] if item in CLAIM_TYPES]
    if name == "check_reporting_time":
        event, reported = (
            read_date(details.get(name), staff_text) for name in ("event_date", "reported_date"))
        return check_reporting_time(connection, claim_types, event, reported)

    amount = details.get("amount")
    if amount is not None and (not isinstance(amount, int) or amount <= 0 or amount not in numbers_in(staff_text)):
        # The AI made the amount up or misread it. Every limit depends on it, so ask.
        return RuleAnswer("ask", "Please write the claim amount in figures, such as ₹5,00,000.")
    document = details.get("document")
    if document not in list_document_names(connection):
        document = None  # an unknown name would wrongly get "No, not needed". Show the whole list instead
    if document and not claim_types:
        claim_types = find_claim_types(connection, document)  # "FIR" alone: say which claims need it
    return check_documents(connection, claim_types, amount, document)


def find_limits(connection: sqlite3.Connection, sections: list[dict], question: str) -> RuleAnswer | None:
    """The approved limits behind these SOP sections, if the question gives something to compare.

    This is the backup for when the AI chose search for a question about a limit.
    """
    cited = [(section["document"], section["section"]) for section in sections]
    rules = [rule for rule in connection.execute("SELECT * FROM rules ORDER BY rule_id").fetchall()
             if (rule["source_document"], rule["source_section"]) in cited]
    if mentions_amount(question):
        claim_types = list_claim_types([rule for rule in rules if rule["comparison"] != "any"])
        if claim_types:
            limits = check_documents(connection, claim_types)
            return RuleAnswer(limits.kind, f"{RULES_SAY}\n\n{limits.text}", limits.sources)
    if mentions_time(question):
        claim_types = list_claim_types([rule for rule in rules if rule["report_within_days"]])
        if claim_types:
            return check_reporting_time(connection, claim_types)  # gives the limit and asks for the dates
    return None


def read_date(text: str | None, staff_text: str) -> date | None:
    """A date counts as missing if it is badly written or staff didn't write it. Then they are asked."""
    try:
        day = date.fromisoformat(text or "")
    except (ValueError, TypeError):
        return None
    said_today = day == date.today() and "today" in staff_text.lower()
    return day if said_today or day.day in numbers_in(staff_text) else None


def list_claim_types(rules: list[sqlite3.Row]) -> list[str]:
    """Every claim type in these rules, once."""
    return list(dict.fromkeys(claim_type for rule in rules for claim_type in split_list(rule["claim_types"])))


def find_claim_types(connection: sqlite3.Connection, document: str) -> list[str]:
    """The claim types that have a rule asking for this document."""
    rows = connection.execute("SELECT claim_types, required_documents FROM rules ORDER BY rule_id").fetchall()
    return list_claim_types([row for row in rows if document in split_list(row["required_documents"])])


def list_document_names(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute("SELECT required_documents FROM rules ORDER BY rule_id")
    return list(dict.fromkeys(name for row in rows for name in split_list(row["required_documents"])))
