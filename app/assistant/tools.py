"""The tools the AI can choose from. All of them only read.

Used by: app/assistant/answer.py.
Edit here: to add a tool, or to change the details the AI must give for one.

The AI only names a tool and its details. Code runs it, and treats the details as unchecked input.
"""
import sqlite3
from datetime import date

from app.assistant.check_answer import mentions_amount, mentions_time, numbers_in
from app.rules.apply_rules import (RuleAnswer, check_believed_limit, check_documents, check_reporting_time,
                                   describe_time_limits)
from app.rules.check_rules import CLAIM_TYPES, split_list

NUMBER_OF_DAYS = "the number of days allowed"
IS_IT_ENOUGH = "is it enough"
RULES_SAY = "Please compare the amount with the approved limits:"

CLAIM_TYPES_FIELD = {"type": "array", "items": {"type": "string", "enum": sorted(CLAIM_TYPES)}}
BELIEF_FIELD = {"type": "string", "description": "A general rule that staff heard or believe, only if they ask "
                                                 "whether it is right. Otherwise leave it out"}
DATE_FIELD = {"type": "string", "description": "Written as 2026-12-31. Leave out if not given"}


def list_tools(connection: sqlite3.Connection) -> list[dict]:
    """Describe the tools for the AI. The document names come from the approved rules."""
    return [
        describe("search_sops", "Find SOP sections about a question.", {
            "query": {"type": "string", "description": "The full question in English, clear without the earlier messages. "
                      "Keep the claim type and what happened. Leave out a part that another tool answers"},
            "topic": {"type": "string", "enum": ["claims work", "something else"],
                      "description": "Claims work includes customers, documents, payments, tickets and time limits"},
            "belief": BELIEF_FIELD,
        }, required=["query", "topic"]),
        describe("get_claim_requirements", "Which documents a claim needs, from the approved rules.", {
            "claim_types": CLAIM_TYPES_FIELD,
            "amount": {"type": "integer", "description": "Claim amount in rupees. Leave out if not given"},
            "document": {"type": "string", "enum": list_document_names(connection),
                         "description": "Only if staff ask about one document"},
            "wanted": {"type": "string", "enum": ["what is needed", IS_IT_ENOUGH],
                       "description": "What staff want to know. Is it enough: they have a document and ask whether "
                                      "it is all that is needed"},
        }, required=["wanted"]),
        describe("check_reporting_time", "Was one claim reported in time? From the approved rules.", {
            "claim_types": CLAIM_TYPES_FIELD,
            "wanted": {"type": "string", "enum": ["in time or late", NUMBER_OF_DAYS],
                       "description": "What staff want to know. In time or late: also for \"Is this too late?\" and "
                                      "\"Can they still report it?\", even without dates"},
            "event_date": {**DATE_FIELD, "description": "Accident, theft or discharge date. " + DATE_FIELD["description"]},
            "reported_date": DATE_FIELD,
            "belief": BELIEF_FIELD,
        }, required=["wanted"]),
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
        believed = find_believed_days(details.get("belief"))
        if believed in numbers_in(staff_text) and claim_types and not event and not reported:
            return check_believed_limit(connection, claim_types, believed)
        # If staff said when it happened, it is about one claim, whatever the AI says.
        if details.get("wanted") == NUMBER_OF_DAYS and claim_types and not mentions_time(staff_text):
            return describe_time_limits(connection, claim_types)[0]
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
    # "Yes, it is needed" would sound like "yes, it is enough", so show the whole list.
    return check_documents(connection, claim_types, amount, document, whole_list=details.get("wanted") == IS_IT_ENOUGH)


def find_limits(connection: sqlite3.Connection, sections: list[dict], question: str, belief: str = "") -> RuleAnswer | None:
    """The approved limits behind these SOP sections, if the question gives something to compare.

    This is the backup for when the AI chose search for a question about a limit.
    """
    cited = [(section["document"], section["section"]) for section in sections]
    rules = [rule for rule in connection.execute("SELECT * FROM rules ORDER BY rule_id").fetchall()
             if (rule["source_document"], rule["source_section"]) in cited]
    if mentions_amount(f"{question} {belief}"):
        claim_types = list_claim_types([rule for rule in rules if rule["comparison"] != "any"])
        if claim_types:
            limits = check_documents(connection, claim_types)
            return RuleAnswer(limits.kind, f"{RULES_SAY}\n\n{limits.text}", limits.sources)
    if mentions_time(f"{question} {belief}"):
        claim_types = list_claim_types([rule for rule in rules if rule["report_within_days"]])
        believed = find_believed_days(belief)
        if claim_types and believed is not None:
            return check_believed_limit(connection, claim_types, believed)
        if claim_types:
            return check_reporting_time(connection, claim_types)  # gives the limit and asks for the dates
    return None


def find_believed_days(belief: str | None) -> int | None:
    """"Customers have 7 days, right?" is about the rule, not one claim. Return the 7, if it is clear."""
    days = [int(number) for number in numbers_in(belief or "") if number < 1_000]
    return days[0] if len(days) == 1 else None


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
