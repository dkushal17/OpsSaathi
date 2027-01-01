"""Checks an answer written by the AI before staff see it, and adds what an older SOP said.

Used by: app/assistant/answer.py. run_tools.py uses the functions about numbers.
Edit here: to make the checks stricter, or to change the note about older versions.
"""
import re
import sqlite3

MULTIPLY = {"k": 1_000, "thousand": 1_000, "l": 100_000, "lac": 100_000, "lakh": 100_000,
            "cr": 10_000_000, "crore": 10_000_000}
AMOUNT_WORD = re.compile(r"\b(thousand|lac|lakh|crore)s?\b", re.IGNORECASE)  # "four lakh"
TIME_WORD = re.compile(r"\b(ago|yesterday|today|last|weeks?|months?|fortnight|two|three|four|five|six|seven|eight|nine|ten"
                       r"|fifteen|twenty|thirty)\b", re.IGNORECASE)
CLAIM_NUMBER = re.compile(r"\b(?:CLM|TKT|POL-[A-Z])[\s-]*\d+", re.IGNORECASE)  # also ticket and policy numbers
NUMBER = re.compile(r"(\d[\d,]*(?:\.\d+)?)(?:\s*(k|thousand|l|lac|lakh|cr|crore)s?\b)?", re.IGNORECASE)


def find_problem(answer: str, source_numbers: list[int], sections: list[dict], question: str) -> str | None:
    """Return why an answer can't be trusted, or None if it passes.

    It can't tell whether a real source supports the meaning of the answer.
    """
    if not answer.strip():
        return "the answer is empty"
    if not source_numbers:
        return "no source was given"
    if not all(1 <= number <= len(sections) for number in source_numbers):
        return "a source was not among the sections found"
    cited = [sections[number - 1] for number in source_numbers]
    allowed = question + " ".join(f" {s['document']} {s['section']} {s['text']}" for s in cited)
    without_list_numbers = re.sub(r"^\s*\d+[.)]\s", "", answer, flags=re.MULTILINE)
    invented = numbers_in(without_list_numbers) - numbers_in(allowed)
    if invented:
        return f"these numbers are not in the sources: {sorted(invented)}"
    return None


def numbers_in(text: str) -> set[float]:
    """Find every number, whatever way it is written: 5,00,000 and 5 lakh are both 500000."""
    return {
        float(digits.replace(",", "")) * MULTIPLY.get(unit.lower(), 1)
        for digits, unit in NUMBER.findall(text)
    }


def mentions_amount(text: str) -> bool:
    """Did staff write an amount, in figures or words? A year also counts, which does no harm."""
    text = without_claim_numbers(text)
    return any(number >= 1_000 for number in numbers_in(text)) or AMOUNT_WORD.search(text) is not None


def mentions_time(text: str) -> bool:
    """Did staff say when something happened, such as "15 days ago", "yesterday" or a date?"""
    text = without_claim_numbers(text)
    return any(number < 1_000 for number in numbers_in(text)) or TIME_WORD.search(text) is not None


def without_claim_numbers(text: str) -> str:
    """CLM-1005 is a name. Read as a number, it would look like an amount of ₹1,005."""
    return CLAIM_NUMBER.sub(" ", text)


def describe_older_version(connection: sqlite3.Connection, source: dict) -> str | None:
    """If an outdated SOP said something else in the same section, say what it was."""
    document_id = source["document"].split(" ")[0]  # "MOT-01 v2.0" -> "MOT-01"
    old = connection.execute(
        """SELECT document, text FROM sop_sections
           WHERE status = 'outdated' AND document LIKE ? AND section = ? ORDER BY effective_date DESC""",
        (f"{document_id} v%", source["section"]),
    ).fetchone()
    if old is None:
        return None
    new_text = connection.execute(
        "SELECT text FROM sop_sections WHERE document = ? AND section = ?", (source["document"], source["section"])
    ).fetchone()["text"]
    changed = [line for line in old["text"].splitlines() if line not in new_text.splitlines()]
    if not changed:
        return None
    return f"Note: the older {old['document']} is no longer used. It said: {' '.join(changed)}"
