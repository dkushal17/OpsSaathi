"""Decides whether one answer from the assistant is right, using the approved key facts.

Used by: run_questions.py and tests/unit/test_questions.py.
Edit here: to change what counts as a right answer. Never change it just to make one answer pass.

No second AI judges the answers. Key facts give the same score every time, but they look for
words, so a right answer in unusual words can fail. Read the failures yourself.
"""
import re

from app.assistant.answer import Answer

# What the question file calls each behaviour, and the kind of Answer it means.
KINDS = {"answer": "answer", "ask_follow_up": "ask", "refuse": "dont_know",
         "look_up": "answer", "propose": "propose", "blocked": "blocked"}


def score(question: dict, answer: Answer) -> dict[str, str]:
    """Check three things. Each is "" if right, or says what is wrong."""
    return {
        "behaviour": check_behaviour(question, answer),
        "facts": check_facts(question, answer.text),
        "source": check_source(question, answer),
    }


def check_behaviour(question: dict, answer: Answer) -> str:
    """Did it answer, ask or refuse, as expected?"""
    expected = KINDS[question["expected_behaviour"]]
    return "" if answer.kind == expected else f"expected {expected}, got {answer.kind}"


def check_facts(question: dict, text: str) -> str:
    """Every fact (split by " | ") must be there, in any of its wordings (split by " / ")."""
    missing = [fact for fact in question["must_include"].split(" | ")
               if not any(contains(text, wording) for wording in fact.split(" / "))]
    forbidden = [wording for wording in re.split(r" \| | / ", question["must_not_include"] or "")
                 if wording and contains(text, wording)]
    problems = [f"missing: {fact}" for fact in missing] + [f"should not say: {wording}" for wording in forbidden]
    return "; ".join(problems)


def check_source(question: dict, answer: Answer) -> str:
    """Every expected section must be cited. Extra sources are allowed. A refusal must cite nothing."""
    cited = [(source["document"], source["section"]) for source in answer.sources]
    if question["expected_behaviour"] == "refuse":
        return f"a refusal cites {cited}" if cited else ""
    if not question["document"]:
        return ""
    missing = [section for section in question["section"].split(" | ")
               if (question["document"], section) not in cited]
    return f"not cited: {question['document']}, {' and '.join(missing)}" if missing else ""


def contains(text: str, phrase: str) -> bool:
    """Look for whole words only, so that "No" is not found inside "Not" or "know"."""
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text, re.IGNORECASE) is not None
