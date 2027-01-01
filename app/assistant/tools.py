"""The tools the AI can choose from. They only read or prepare: none of them saves anything.

Used by: app/assistant/answer.py.
Edit here: to add a tool, or to change the details the AI must give for one.

The AI only names a tool and its details. Code runs it, and treats the details as unchecked input.
"""
import sqlite3
from datetime import date

from app.actions.find_claim import (ASK_CLAIM_NUMBER, describe_claim, find_claim_numbers, find_section,
                                    read_claim_number)
from app.actions.propose import TICKET_CATEGORIES, ActionAnswer, propose_status_update, propose_ticket
from app.actions.status_rules import ALLOWED_CHANGES
from app.assistant.check_answer import mentions_amount, mentions_time, numbers_in, without_claim_numbers
from app.rules.apply_rules import (RuleAnswer, check_believed_limit, check_documents, check_reporting_time,
                                   describe_time_limits)
from app.rules.check_rules import CLAIM_TYPES, split_list

NUMBER_OF_DAYS = "the number of days allowed"
IS_IT_ENOUGH = "is it enough"
NOT_CLEAR = "not clear"
RULES_SAY = "Please compare the amount with the approved limits:"
CHANGE_TOOLS = ("propose_ticket", "propose_status_update")
CLAIM_TOOLS = ("get_claim_status", *CHANGE_TOOLS)

CLAIM_TYPES_FIELD = {"type": "array", "items": {"type": "string", "enum": sorted(CLAIM_TYPES)}}
BELIEF_FIELD = {"type": "string", "description": "A general rule that staff heard or believe, only if they ask "
                                                 "whether it is right. Otherwise leave it out"}
DATE_FIELD = {"type": "string", "description": "Written as 2026-12-31. Leave out if not given"}
CLAIM_ID_FIELD = {"type": "string", "description": "Such as CLM-1005. Leave out if staff did not write the number"}


def list_tools(connection: sqlite3.Connection) -> list[dict]:
    """Describe the tools for the AI. Names and meanings come from the approved rules and the current SOP."""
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
        describe("get_claim_status", "Look up one claim in our database: its status and its missing documents.", {
            "claim_id": CLAIM_ID_FIELD,
        }),
        describe("propose_ticket", "Prepare a ticket. Staff confirm it later.", {
            "claim_id": CLAIM_ID_FIELD,
            "category": {"type": "string", "enum": [*TICKET_CATEGORIES, NOT_CLEAR], "description":
                         "The one that fits best. Not clear: only if staff did not say what the problem is.\n"
                         + read_sop_table(connection, "When to raise a ticket", "Ticket category: ")},
            "description": {"type": "string", "description": "The problem in one or two sentences, in English. "
                                                             "Use only what staff wrote"},
        }, required=["category"]),
        describe("propose_status_update", "Prepare a status change of one claim. Staff confirm it later.", {
            "claim_id": CLAIM_ID_FIELD,
            "new_status": {"type": "string", "enum": list(ALLOWED_CHANGES), "description": "Leave out if staff did not "
                           "say it.\n" + read_sop_table(connection, "What each status means", "Status: ")},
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
        believed = find_believed_days(details.get("belief"))
        if believed in numbers_in(staff_text) and claim_types and not event and not reported:
            return check_believed_limit(connection, claim_types, believed)
        # If staff said when it happened, it is about one claim, whatever the AI says.
        if details.get("wanted") == NUMBER_OF_DAYS and claim_types and not mentions_time(staff_text):
            return describe_time_limits(connection, claim_types)[0]
        return check_reporting_time(connection, claim_types, event, reported)

    amount = details.get("amount")
    written = numbers_in(without_claim_numbers(staff_text))
    if amount is not None and (not isinstance(amount, int) or amount <= 0 or amount not in written):
        # The AI made the amount up or misread it. Every limit depends on it, so ask.
        return RuleAnswer("ask", "Please write the claim amount in figures, such as ₹5,00,000.")
    document = details.get("document")
    if document not in list_document_names(connection):
        document = None  # an unknown name would wrongly get "No, not needed". Show the whole list instead
    if document and not claim_types:
        claim_types = find_claim_types(connection, document)  # "FIR" alone: say which claims need it
    # "Yes, it is needed" would sound like "yes, it is enough", so show the whole list.
    return check_documents(connection, claim_types, amount, document, whole_list=details.get("wanted") == IS_IT_ENOUGH)


def run_claim_tool(connection: sqlite3.Connection, name: str, details: dict, question: str,
                   staff_text: str) -> RuleAnswer | ActionAnswer:
    """Run one of the three tools about one claim. They look up or prepare, and save nothing."""
    claim_id = read_claim_number(details.get("claim_id"), staff_text)
    if name == "get_claim_status":
        return describe_claim(connection, claim_id)
    if name == "propose_status_update":
        return propose_status_update(connection, claim_id, details.get("new_status"))
    # A ticket may have no claim. But a number that the AI made up or left out must not turn into "no claim".
    if claim_id is None and (details.get("claim_id") or find_claim_numbers(question)):
        return ActionAnswer("ask", ASK_CLAIM_NUMBER)
    description = str(details.get("description") or "")
    if numbers_in(description) - numbers_in(staff_text):  # invented by the AI, and staff could overlook it
        return ActionAnswer("ask", "Please describe the problem again, and write every number in figures.")
    return propose_ticket(connection, claim_id, details.get("category"), description)


def find_left_out_claims(choices: list[tuple[str, dict]], question: str) -> list[str]:
    """Claims that staff wrote but the AI did not use: for "Approve CLM-1010 and CLM-1003" it picked only the first."""
    used = {read_claim_number(details.get("claim_id"), question) for name, details in choices if name in CLAIM_TOOLS}
    return [number for number in find_claim_numbers(question) if number not in used] if used else []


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


def read_sop_table(connection: sqlite3.Connection, title: str, start: str) -> str:
    """The lines of an SOP table, word for word. So if the SOP changes, the AI is told the new meaning too."""
    section = find_section(connection, title)
    return "\n".join(line for line in (section["text"] if section else "").splitlines() if line.startswith(start))


def list_document_names(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute("SELECT required_documents FROM rules ORDER BY rule_id")
    return list(dict.fromkeys(name for row in rows for name in split_list(row["required_documents"])))
