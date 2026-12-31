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

QUESTIONS = read_csv(PROJECT_FOLDER / "tests" / "expected" / "questions.csv")
SOPS = PROJECT_FOLDER / "data" / "sops"
PDF_SOURCE = PROJECT_FOLDER / "data" / "pdf_source"

EXPECTED_COUNTS = {
    "fact": 8, "exact_limit": 7, "old_or_current": 4, "details_missing": 3,
    "not_covered": 7, "outside": 2, "claim_lookup": 4, "action": 5,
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


def contains(text: str, phrase: str) -> bool:
    """Look for whole words only, so that "No" is not found inside "Not" or "know"."""
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text, re.IGNORECASE) is not None


def test_only_whole_words_match():
    assert contains("No, it is not needed.", "no")
    assert not contains("I know this one.", "no")


def test_counts_and_ids():
    assert Counter(q["type"] for q in QUESTIONS) == EXPECTED_COUNTS
    assert len({q["id"] for q in QUESTIONS}) == len(QUESTIONS)
    assert len({q["question"] for q in QUESTIONS}) == len(QUESTIONS)


@pytest.mark.parametrize("question", QUESTIONS, ids=lambda q: q["id"])
def test_expected_answer_passes_its_own_checks(question):
    answer = question["expected_answer"]
    for fact in question["must_include"].split(" | "):
        assert any(contains(answer, wording) for wording in fact.split(" / ")), fact
    for wording in re.split(r" \| | / ", question["must_not_include"] or ""):
        assert not wording or not contains(answer, wording), wording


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
