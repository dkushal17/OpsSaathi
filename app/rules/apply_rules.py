"""Answers questions about exact limits from the approved rules. No AI is used here.

Used by: the tests now, and the assistant's tools later in Stage 3.
Edit here: how an amount or a number of days is compared, or the wording of these answers.
To change a limit itself, edit data/rules.csv instead.
"""
import sqlite3
from dataclasses import dataclass, field
from datetime import date

from app.rules.check_rules import CLAIM_TYPES, split_list

ASK_MANAGER = "Please ask your claims manager."


@dataclass
class RuleAnswer:
    """kind is "answer", "ask" (details are missing) or "cannot_check" (no rule can decide it)."""
    kind: str
    text: str
    sources: list[dict] = field(default_factory=list)  # each has a document, section and quote


def check_documents(connection: sqlite3.Connection, claim_types: list[str],
                    amount: int | None = None, document: str | None = None) -> RuleAnswer:
    """Which documents are needed? With a document name: is that one needed?"""
    if not claim_types:
        return RuleAnswer("ask", "Please tell me the claim type (motor own damage, motor theft, "
                                 "health illness or health accident) and the claim amount.")
    texts, sources = {}, []
    for claim_type in claim_types:
        rules = [rule for rule in find_rules(connection, claim_type) if rule["required_documents"]]
        if not rules:
            return no_rules_loaded()
        if document:
            texts[claim_type], used = describe_one_document(rules, amount, document)
        else:
            texts[claim_type], used = describe_all_documents(rules, amount), rules
        sources += used
    return RuleAnswer("answer", join_texts(texts), list_sources(sources))


def check_reporting_time(connection: sqlite3.Connection, claim_types: list[str],
                         event_date: date | None = None, reported_date: date | None = None) -> RuleAnswer:
    """Was the claim reported in time? The day of the event is not counted."""
    missing = [] if claim_types else ["the claim type"]
    if event_date is None:
        missing.append("the date of the accident or theft (or the discharge date for a health claim)")
    if reported_date is None:
        missing.append("the date the claim was reported")
    if missing:
        return ask_for_dates(connection, claim_types, f"Please tell me {' and '.join(missing)}.")
    days = (reported_date - event_date).days
    if days < 0:
        return RuleAnswer("ask", "The reported date is before the event. Please check both dates.")

    texts, sources = {}, []
    for claim_type in claim_types:
        rule = next((r for r in find_rules(connection, claim_type) if r["report_within_days"]), None)
        if rule is None:
            return no_rules_loaded()
        if reported_date.isoformat() < rule["effective_date"]:
            return RuleAnswer("cannot_check", f"{rule['source_document']} started on {long_date(date.fromisoformat(rule['effective_date']))}, and "
                              f"this claim was reported before that. Its limit may not apply. {ASK_MANAGER}")
        result = "late" if days > rule["report_within_days"] else "in time"
        texts[claim_type] = (f"The {{claim}} is {result}. The event was on {long_date(event_date)} and it was reported "
                             f"on {long_date(reported_date)}, {days} day{'' if days == 1 else 's'} later. The limit is "
                             f"{rule['report_within_days']} days, and the day of the event is not counted.")
        sources.append(rule)
    return RuleAnswer("answer", join_texts(texts), list_sources(sources))


def ask_for_dates(connection: sqlite3.Connection, claim_types: list[str], question: str) -> RuleAnswer:
    """Ask for what is missing, and already tell staff the limit if the claim type is known."""
    texts, sources = {}, []
    for claim_type in claim_types:
        rule = next((r for r in find_rules(connection, claim_type) if r["report_within_days"]), None)
        if rule is None:
            return no_rules_loaded()
        texts[claim_type] = (f"The limit for a {{claim}} is {rule['report_within_days']} days, "
                             "and the day of the event is not counted.")
        sources.append(rule)
    return RuleAnswer("ask", "\n\n".join([join_texts(texts), question] if texts else [question]), list_sources(sources))


def find_rules(connection: sqlite3.Connection, claim_type: str) -> list[dict]:
    """Return the rules for one claim type, each with the start date of its SOP.

    If one of them no longer points at a current SOP section, return none: leaving out only that
    rule would tell staff that fewer documents are needed.
    """
    if claim_type not in CLAIM_TYPES:
        raise ValueError(f"Unknown claim type: {claim_type}")
    rows = connection.execute(
        """SELECT rules.*, effective_date, status FROM rules LEFT JOIN sop_sections
           ON document = source_document AND section = source_section ORDER BY rule_id"""
    )
    rules = [dict(row) for row in rows if claim_type in split_list(row["claim_types"])]
    return rules if all(rule["status"] == "current" for rule in rules) else []


def is_needed(rule: dict, amount: int) -> bool:
    """The one place where an amount is compared with a limit."""
    if rule["comparison"] == "above":
        return amount > rule["amount"]
    if rule["comparison"] == "at_least":
        return amount >= rule["amount"]
    return True  # "any"


def describe_all_documents(rules: list[dict], amount: int | None) -> str:
    """List the documents for this amount. Without an amount, list them for every limit."""
    if amount is None:
        lines = [f"- {limit_in_words(rule)}: {', '.join(split_list(rule['required_documents']))}" for rule in rules]
        return "\n".join(["Documents for a {claim}:", *lines])
    needed = [name for rule in rules if is_needed(rule, amount) for name in split_list(rule["required_documents"])]
    lines = [f"Documents needed for a {{claim}} of {rupees(amount)}:", *(f"- {name}" for name in needed)]
    for rule in rules:
        if not is_needed(rule, amount):
            lines.append(f"Not needed: {rule['required_documents']} (only for {limit_in_words(rule)}).")
    return "\n".join(lines)


def describe_one_document(rules: list[dict], amount: int | None, document: str) -> tuple[str, list[dict]]:
    """Say yes or no for one document. Also return the rules that decided it."""
    for rule in rules:
        for name in split_list(rule["required_documents"]):
            if name.lower() == document.lower():
                reason = f"{name}: needed for {limit_in_words(rule)}."
                if rule["comparison"] == "any":
                    return f"Yes, it is needed for every {{claim}}. {reason}", [rule]
                if amount is None:
                    return f"For a {{claim}}, it depends on the amount. {reason}", [rule]
                # "Yes" alone could be misread if staff ask "Can I skip it?"
                answer = "Yes, it is needed for" if is_needed(rule, amount) else "No, it is not needed for"
                return f"{answer} a {{claim}} of {rupees(amount)}. {reason}", [rule]
    return f"No. The SOP does not list \"{document}\" for a {{claim}}.", rules


def limit_in_words(rule: dict) -> str:
    """Write the limit the way the SOPs do, such as "above ₹5,00,000"."""
    if rule["comparison"] == "above":
        return f"claims above {rupees(rule['amount'])}"
    if rule["comparison"] == "at_least":
        return f"claims of {rupees(rule['amount'])} and above"
    return "any amount"


def rupees(amount: int) -> str:
    """Write 500001 as ₹5,00,001: the last three digits, then groups of two."""
    digits = str(amount)
    first, last_three = digits[:-3], digits[-3:]
    groups = []
    while first:
        groups.insert(0, first[-2:])
        first = first[:-2]
    return "₹" + ",".join([*groups, last_three])


def long_date(day: date) -> str:
    """Write 2026-12-10 as 10 December 2026, so that staff notice a misread date."""
    return f"{day.day} {day:%B %Y}"


def join_texts(texts: dict[str, str]) -> str:
    """Give one answer if it is the same for every claim type, otherwise one for each type."""
    if len(set(texts.values())) == 1:
        areas = {claim_type.split("_")[0] for claim_type in texts}
        name = next(iter(texts)).replace("_", " ") if len(texts) == 1 else " or ".join(sorted(areas))
        return next(iter(texts.values())).replace("{claim}", f"{name} claim")
    return "\n\n".join(
        text.replace("{claim}", f"{claim_type.replace('_', ' ')} claim") for claim_type, text in texts.items()
    )


def list_sources(rules: list[dict]) -> list[dict]:
    """The SOP section and quote behind each rule, without repeats."""
    sources = []
    for rule in rules:
        source = {"document": rule["source_document"], "section": rule["source_section"], "quote": rule["quote"]}
        if source not in sources:
            sources.append(source)
    return sources


def no_rules_loaded() -> RuleAnswer:
    """load_rules.py leaves the table empty when a rule is wrong. Guessing would be worse."""
    return RuleAnswer("cannot_check", "I can't check this limit, because the approved rules are missing "
                                      f"or don't match the current SOPs. {ASK_MANAGER}")
