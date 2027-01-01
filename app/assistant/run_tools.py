"""Runs the tool that the AI chose. Its details are checked first, as if a stranger had typed them.

Used by: app/assistant/answer.py.
Edit here: what happens after the AI chose a tool, or which of its details are refused.
What the AI can choose is in tools.py. Nothing here saves anything.
"""
import sqlite3
from datetime import date

from app.actions.find_claim import (ASK_CLAIM_NUMBER, describe_claim, describe_documents, find_claim,
                                    find_claim_numbers, find_missing_documents, no_such_claim, read_claim_number)
from app.actions.propose import ActionAnswer, propose_status_update, propose_ticket
from app.assistant.check_answer import mentions_amount, mentions_time, numbers_in, without_claim_numbers
from app.assistant.tools import IS_IT_ENOUGH, NUMBER_OF_DAYS, list_document_names
from app.rules.apply_rules import (RuleAnswer, check_believed_limit, check_documents, check_reporting_time,
                                   describe_time_limits, long_date, rupees)
from app.rules.check_rules import CLAIM_TYPES, split_list

RULES_SAY = "Please compare the amount with the approved limits:"


def run_limit_tool(connection: sqlite3.Connection, name: str, details: dict, question: str,
                   staff_text: str) -> RuleAnswer:
    """Run one of the two tools that use the approved rules.

    If staff wrote a claim number, our database fills in what they left out.
    """
    check = check_time if name == "check_reporting_time" else check_papers
    claim_id = read_claim_number(details.get("claim_id"), staff_text)
    if claim_id is None:
        return check(connection, details, staff_text)
    claim = find_claim(connection, claim_id)
    if claim is None:
        return RuleAnswer("answer", no_such_claim(claim_id))
    # Now only the last message counts: an amount in an earlier one may belong to another claim.
    answer = check(connection, details, question, claim)
    return RuleAnswer(answer.kind, f"{claim_id}: {answer.text}", answer.sources)


def check_time(connection: sqlite3.Connection, details: dict, staff_text: str, claim: dict | None = None) -> RuleAnswer:
    """Was it reported in time, or how many days are allowed?"""
    claim_types = read_claim_types(details, claim)
    event, reported = (read_date(details.get(name), staff_text) for name in ("event_date", "reported_date"))
    believed = find_believed_days(details.get("belief"))
    if believed in numbers_in(staff_text) and claim_types and not event and not reported:
        return check_believed_limit(connection, claim_types, believed)
    saved_event = date.fromisoformat(claim["event_date"]) if claim else None
    saved_reported = date.fromisoformat(claim["reported_date"]) if claim else None
    event, reported = event or saved_event, reported or saved_reported
    # If staff said when it happened, it is about one claim, whatever the AI says.
    if details.get("wanted") == NUMBER_OF_DAYS and claim_types and not mentions_time(staff_text):
        return describe_time_limits(connection, claim_types, event)[0]
    answer = check_reporting_time(connection, claim_types, event, reported)
    if claim and (event, reported) != (saved_event, saved_reported):
        answer.text += (f"\n\nNote: in our database, the event was on {long_date(saved_event)} and it was reported on "
                        f"{long_date(saved_reported)}.")
    return answer


def check_papers(connection: sqlite3.Connection, details: dict, staff_text: str, claim: dict | None = None) -> RuleAnswer:
    """Which documents are needed, or is one of them needed?"""
    if claim:
        documents = find_missing_documents(connection, claim)
        if documents.problem:  # such as a claim from before the current SOP
            return RuleAnswer("cannot_check", describe_documents(documents))
    claim_types = read_claim_types(details, claim)
    amount = read_amount(details.get("amount"), staff_text)
    if amount is None and details.get("amount") is not None and (claim is None or mentions_amount(staff_text)):
        # The AI made the amount up or misread it. Every limit depends on it, so ask.
        return RuleAnswer("ask", "Please write the claim amount in figures, such as ₹5,00,000.")
    saved = claim["amount"] if claim else None
    document = details.get("document")
    if document not in list_document_names(connection):
        document = None  # an unknown name would wrongly get "No, not needed". Show the whole list instead
    if document and not claim_types:
        claim_types = find_claim_types(connection, document)  # "FIR" alone: say which claims need it
    # "Yes, it is needed" would sound like "yes, it is enough", so show the whole list.
    is_enough = details.get("wanted") == IS_IT_ENOUGH
    answer = check_documents(connection, claim_types, amount or saved, document, whole_list=is_enough)
    if amount and saved and amount != saved:  # staff ask "what if", or the AI took the wrong number
        answer.text += f"\n\nNote: in our database, the amount is {rupees(saved)}."
    return answer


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
    used = {read_claim_number(details.get("claim_id"), question) for _, details in choices if details.get("claim_id")}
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


def read_claim_types(details: dict, claim: dict | None) -> list[str]:
    """The type of a claim in our database is known. Otherwise take what the AI understood, if such a type exists."""
    return [claim["claim_type"]] if claim else [item for item in details.get("claim_types") or [] if item in CLAIM_TYPES]


def read_amount(amount: int | None, staff_text: str) -> int | None:
    """An amount counts as missing if staff did not write it. CLM-1005 is not an amount of ₹1,005."""
    is_written = isinstance(amount, int) and amount > 0 and amount in numbers_in(without_claim_numbers(staff_text))
    return amount if is_written else None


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
