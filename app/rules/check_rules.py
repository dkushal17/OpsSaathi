"""Checks each rule in data/rules.csv against the SOP section it came from.

Used by: app/rules/load_rules.py.
Edit here: to add a check, or if the SOPs start using new wording for limits.

Each check returns a list of problems in plain words. An empty list means it passed.
These checks can't tell whether a rule is complete or has the right claim type.
That is why a person still approves every rule.
"""
import re

CLAIM_TYPES = {"motor_own_damage", "motor_theft", "health_illness", "health_accident"}

# How the SOPs write a limit, and what it means for the comparison.
WORDINGS = {
    "above": r"above ₹[\d,]+",
    "at_least": r"₹[\d,]+ and above",
    "any": r"any amount|whatever the amount",
}


def split_list(text: str | None) -> list[str]:
    """Change "RC copy; FIR copy" to ["RC copy", "FIR copy"]."""
    return [item.strip() for item in (text or "").split(";") if item.strip()]


def check_rule(rule: dict, sections: dict[tuple[str, str], dict]) -> list[str]:
    """Run every check that needs only this one rule."""
    problems = check_filled_in(rule)
    if problems:
        return problems  # the other checks need these values
    return check_source(rule, sections) + check_facts(rule) + check_wording(rule)


def check_filled_in(rule: dict) -> list[str]:
    """Is every value present and allowed?"""
    problems = []
    if rule["status"] not in ("draft", "approved"):
        problems.append(f"status must be draft or approved, not {rule['status']}")
    claim_types = split_list(rule["claim_types"])
    if not claim_types or not set(claim_types) <= CLAIM_TYPES:
        problems.append(f"unknown claim type in: {rule['claim_types']}")
    if rule["comparison"] not in WORDINGS:
        problems.append(f"comparison must be any, above or at_least, not {rule['comparison']}")
    if (rule["comparison"] == "any") != (rule["amount"] is None):
        problems.append("above and at_least need an amount, and any must not have one")
    if not (rule["amount"] or "0").isdigit() or not (rule["report_within_days"] or "0").isdigit():
        problems.append("amount and days must be plain numbers, such as 500000")
    if bool(rule["required_documents"]) == bool(rule["report_within_days"]):
        problems.append("a rule needs either documents or days, not both")
    if not rule["quote"]:
        problems.append("the quote is missing")
    return problems


def check_source(rule: dict, sections: dict[tuple[str, str], dict]) -> list[str]:
    """Is the quote really in that section, and is the SOP current?"""
    section = sections.get((rule["source_document"], rule["source_section"]))
    if section is None:
        return [f"no such section: {rule['source_document']}, {rule['source_section']}"]
    problems = []
    if section["status"] != "current":
        problems.append(f"{rule['source_document']} is {section['status']}")
    # Line breaks don't matter, so compare with single spaces.
    if " ".join(rule["quote"].split()) not in " ".join(section["text"].split()):
        problems.append("the quote is not in the SOP section")
    return problems


def check_facts(rule: dict) -> list[str]:
    """Are the amount, the days and every document name in the quote?"""
    quote = rule["quote"].lower()
    problems = []
    if rule["amount"]:
        amounts = [int(text.replace(",", "")) for text in re.findall(r"₹(\d[\d,]*)", quote)]
        if amounts != [int(rule["amount"])]:
            problems.append(f"the amount is {rule['amount']}, but the quote says {amounts}")
    if rule["report_within_days"] and f"within {rule['report_within_days']} days" not in quote:
        problems.append(f"\"within {rule['report_within_days']} days\" is not in the quote")
    for document in split_list(rule["required_documents"]):
        if document.lower() not in quote:
            problems.append(f"the document \"{document}\" is not in the quote")
    return problems


def check_wording(rule: dict) -> list[str]:
    """Does "above" or "and above" in the quote match the rule?"""
    if rule["report_within_days"]:
        return []  # time limits have no amount to compare
    found = [name for name, pattern in WORDINGS.items() if re.search(pattern, rule["quote"], re.IGNORECASE)]
    if found != [rule["comparison"]]:
        return [f"the rule says {rule['comparison']}, but the quote means {' and '.join(found) or 'nothing clear'}"]
    return []


def find_clashes(rules: list[dict]) -> dict[str, list[str]]:
    """Find rules that give one claim type the same document, or a time limit, twice."""
    first_rule = {}
    problems = {}
    for rule in rules:
        needs = split_list(rule["required_documents"])
        if rule["report_within_days"]:
            needs.append("a time limit")
        for claim_type in split_list(rule["claim_types"]):
            for need in needs:
                earlier = first_rule.setdefault((claim_type, need.lower()), rule["rule_id"])
                if earlier != rule["rule_id"]:
                    message = f"clashes with {earlier}: both give {claim_type} {need}"
                    problems.setdefault(rule["rule_id"], []).append(message)
                    problems.setdefault(earlier, []).append(message.replace(earlier, rule["rule_id"]))
    return problems
