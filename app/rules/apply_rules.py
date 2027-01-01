"""Answers questions about exact limits from the approved rules. No AI is used here.

Used by: the tests now, and the assistant's tools later in Stage 3.
Edit here: how an amount or a number of days is compared, or the wording of these answers.
To change a limit itself, edit data/rules.csv instead.
"""
import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.rules.check_rules import CLAIM_TYPES, split_list

ASK_MANAGER = "Please ask your claims manager."


@dataclass
class RuleAnswer:
    """kind is "answer", "ask" (details are missing) or "cannot_check" (no rule can decide it)."""
    kind: str
    text: str
    sources: list[dict] = field(default_factory=list)  # each has a document, section and quote


def check_documents(connection: sqlite3.Connection, claim_types: list[str],
                    amount: int | None = None, document: str | None = None, whole_list: bool = False) -> RuleAnswer:
    """Which documents are needed? With a document name: is that one needed?

    With whole_list too: when that one is needed, and then every document.
    """
    if not claim_types:
        return RuleAnswer("ask", "Please tell me the claim type (motor own damage, motor theft, "
                                 "health illness or health accident) and the claim amount.")
    texts, sources, notes = {}, [], []
    for claim_type in claim_types:
        rules = [rule for rule in find_rules(connection, claim_type) if rule["required_documents"]]
        if not rules:
            return no_rules_loaded()
        if document and not whole_list:
            texts[claim_type], used = describe_one_document(rules, amount, document)
        else:
            first_line = describe_limit(rules, document) if document else ""
            texts[claim_type], used = first_line + describe_all_documents(rules, amount), rules
        if document:
            notes += find_sop_notes(rules, document)
        sources += used
    text = join_texts(texts)
    if notes:
        text += f"\n\nThe SOP also says: {' '.join(dict.fromkeys(notes))}"
    return RuleAnswer("answer", text, list_sources(sources))


def check_reporting_time(connection: sqlite3.Connection, claim_types: list[str],
                         event_date: date | None = None, reported_date: date | None = None) -> RuleAnswer:
    """Was the claim reported in time? The day of the event is not counted."""
    missing = [] if claim_types else ["the claim type"]
    if event_date is None:
        missing.append("the date of the accident or theft (or the discharge date for a health claim)")
    if reported_date is None:
        missing.append("the date the claim was reported")
    if missing:
        return ask_for_dates(connection, claim_types, f"Please tell me {' and '.join(missing)}.", event_date)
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
    answer = RuleAnswer("answer", join_texts(texts), list_sources(sources))
    return add_late_claim_steps(connection, answer) if "is late." in answer.text else answer


def ask_for_dates(connection: sqlite3.Connection, claim_types: list[str], question: str,
                  event_date: date | None = None) -> RuleAnswer:
    """Ask for what is missing, and already tell staff what is known: the limit and the last day."""
    if not claim_types:
        return RuleAnswer("ask", question)
    limits, _ = describe_time_limits(connection, claim_types, event_date)
    if limits.kind != "answer":
        return limits
    answer = add_late_claim_steps(connection, RuleAnswer("ask", limits.text, limits.sources))
    return RuleAnswer("ask", f"{answer.text}\n\n{question}", answer.sources)


def add_late_claim_steps(connection: sqlite3.Connection, answer: RuleAnswer) -> RuleAnswer:
    """Add what the SOP says about late claims, word for word, so that nobody sends the customer away."""
    row = connection.execute(
        """SELECT document, section, text FROM sop_sections
           WHERE section LIKE '%Claims reported late' AND status = 'current' AND access = 'All staff'"""
    ).fetchone()
    steps = " ".join(line for line in row["text"].splitlines() if "late claim" in line.lower()) if row else ""
    if not steps:
        return answer
    source = {"document": row["document"], "section": row["section"], "quote": steps}
    return RuleAnswer(answer.kind, f"{answer.text}\n\nFor late claims, the SOP says: {steps}", [*answer.sources, source])


def check_believed_limit(connection: sqlite3.Connection, claim_types: list[str], believed: int) -> RuleAnswer:
    """Staff ask "is the limit 7 days?". Say yes or no, and always repeat the number that is meant."""
    limits, days = describe_time_limits(connection, claim_types)
    if limits.kind != "answer" or len(days) > 1:
        return limits
    start = f"Yes, the limit is {believed} days." if days == {believed} else f"No, the limit is not {believed} days."
    answer = RuleAnswer("answer", f"{start} {limits.text}", limits.sources)
    # "It came in after 10 days" can end up here too, and then the claim is late.
    return add_late_claim_steps(connection, answer) if believed > max(days) else answer


def describe_time_limits(connection: sqlite3.Connection, claim_types: list[str],
                         event_date: date | None = None) -> tuple[RuleAnswer, set[int]]:
    """The reporting limit of each claim type in words, and the different numbers of days.

    With an event date, also the last day to report.
    """
    texts, used = {}, []
    for claim_type in claim_types:
        rule = next((r for r in find_rules(connection, claim_type) if r["report_within_days"]), None)
        if rule is None:
            return no_rules_loaded(), set()
        texts[claim_type] = (f"The limit for a {{claim}} is {rule['report_within_days']} days, "
                             "and the day of the event is not counted.")
        last_day = event_date + timedelta(days=rule["report_within_days"]) if event_date else None
        if last_day and last_day.isoformat() >= rule["effective_date"]:  # before that, an older limit applied
            texts[claim_type] += f" The event was on {long_date(event_date)}. The last day to report is {long_date(last_day)}."
        used.append(rule)
    return RuleAnswer("answer", join_texts(texts), list_sources(used)), {rule["report_within_days"] for rule in used}


def find_rules(connection: sqlite3.Connection, claim_type: str) -> list[dict]:
    """Return the rules for one claim type, each with the start date of its SOP.

    If one of them no longer points at a current SOP section, return none: leaving out only that
    rule would tell staff that fewer documents are needed.
    """
    if claim_type not in CLAIM_TYPES:
        raise ValueError(f"Unknown claim type: {claim_type}")
    rows = connection.execute(
        """SELECT rules.*, effective_date, status, text FROM rules LEFT JOIN sop_sections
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


def describe_limit(rules: list[dict], document: str) -> str:
    """When one document is needed, as a first line above the whole list. Empty if this claim never needs it."""
    for rule in rules:
        for name in split_list(rule["required_documents"]):
            if name.lower() == document.lower():
                return f"{name}: needed for {limit_in_words(rule)}.\n\n"
    return ""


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


def find_sop_notes(rules: list[dict], document: str) -> list[str]:
    """What the SOP says about a document outside its table, such as who prepares it. Word for word.

    The rules only know when a document is needed, so without this staff would miss the rest.
    """
    names = [name.lower() for rule in rules for name in split_list(rule["required_documents"])]
    longer_names = [name for name in names if document.lower() in name and name != document.lower()]
    notes = []
    for line in dict.fromkeys(line for rule in rules for line in rule["text"].splitlines()):
        rest = line.lower()
        for name in longer_names:  # "second surveyor report" is not about the "surveyor report"
            rest = rest.replace(name, "")
        if document.lower() in rest and " | " not in line and not line.startswith("- "):
            notes.append(line)
    return notes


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
