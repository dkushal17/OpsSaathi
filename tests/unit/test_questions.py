"""Checks that the question file has no mistakes. It does not test the assistant.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you add questions (change EXPECTED_COUNTS) or a new SOP file.

How to read tests/expected/questions.csv:
  " | " means AND: every fact must be in the answer.
  " / " means OR: any one of these wordings is accepted.
"""
import re
from collections import Counter

import openpyxl
import pytest
from docx import Document

from app.config import PROJECT_FOLDER, SAMPLE_DATA_FOLDER
from app.database import read_csv
from tests import practice_actions, practice_limits, practice_random
from tests.scoring import check_facts, contains

QUESTIONS = read_csv(PROJECT_FOLDER / "tests" / "expected" / "questions.csv")
SOPS = PROJECT_FOLDER / "data" / "sops"
PDF_SOURCE = PROJECT_FOLDER / "data" / "pdf_source"

EXPECTED_COUNTS = {
    "fact": 8, "exact_limit": 7, "old_or_current": 4, "details_missing": 3,
    "not_covered": 8, "outside": 2, "claim_lookup": 4, "action": 5,
}
UNKNOWN_CLAIM = "CLM-1099"  # used on purpose: this claim must not exist


def read_section_titles() -> dict[str, set[str]]:
    """Return the section titles in each SOP, such as {"REG-01 v1.0": {"1. Purpose", ...}}."""
    titles = {}
    # Names look like "REG-01_v1.0_Claim_Registration.docx".
    for file in [*SOPS.glob("*.docx"), *PDF_SOURCE.glob("*.docx")]:
        document = " ".join(file.name.split("_")[:2])
        titles[document] = {p.text for p in Document(file).paragraphs if p.style.name == "Heading 1"}
    for file in SOPS.glob("*.xlsx"):
        document = " ".join(file.name.split("_")[:2])
        titles[document] = {sheet["A1"].value for sheet in openpyxl.load_workbook(file)}
    return titles


def test_no_locked_question_is_used_for_practice():
    """A question that the app was improved with can't show how good the app is."""
    practice = [row["question"] for name in ("practice_questions.csv", "practice_sections.csv")
                for row in read_csv(PROJECT_FOLDER / "tests" / name)]
    assert len(set(practice)) == len(practice)
    for module in (practice_limits, practice_random):
        lists = [value for value in vars(module).values() if isinstance(value, list)]  # also lists added later
        practice += [row[0] for questions in lists for row in questions]
    cases = [case for group in practice_actions.CASES.values() for case in group]
    practice += [message for case in cases for message in (case.message, *case.earlier)]
    assert len(practice) > 150
    assert {q["question"].lower() for q in QUESTIONS} & {question.lower() for question in practice} == set()


def test_only_whole_words_match():
    assert contains("No, it is not needed.", "no")
    assert not contains("I know this one.", "no")
    assert not contains("The casino is late.", "no")


def test_counts_and_ids():
    assert Counter(q["type"] for q in QUESTIONS) == EXPECTED_COUNTS
    assert len({q["id"] for q in QUESTIONS}) == len(QUESTIONS)
    assert len({q["question"] for q in QUESTIONS}) == len(QUESTIONS)


@pytest.mark.parametrize("question", QUESTIONS, ids=lambda q: q["id"])
def test_expected_answer_passes_its_own_checks(question):
    assert check_facts(question, question["expected_answer"]) == ""


def test_sources_are_real_sections():
    titles = read_section_titles()
    for question in QUESTIONS:
        if question["document"]:
            for section in question["section"].split(" | "):
                assert section in titles[question["document"]], question["id"]


def test_refusals_have_no_source_and_sop_answers_have_one():
    for question in QUESTIONS:
        if question["expected_behaviour"] == "refuse":
            assert question["document"] is None, question["id"]
        if question["expected_behaviour"] == "answer":
            assert question["document"] and question["section"], question["id"]


def test_claims_in_questions_exist():
    known = {claim["claim_id"] for claim in read_csv(SAMPLE_DATA_FOLDER / "claims.csv")}
    assert UNKNOWN_CLAIM not in known
    for question in QUESTIONS:
        for claim_id in re.findall(r"CLM-\d+", question["question"]):
            assert claim_id in known | {UNKNOWN_CLAIM}, question["id"]
