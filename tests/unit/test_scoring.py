"""Checks that the scoring finds wrong answers. It uses no AI.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you change what counts as a right answer in tests/scoring.py.
"""
from contextlib import closing, nullcontext

import pytest

from app.actions.propose import Proposal
from app.assistant.answer import Answer
from app.database import connect, prepare_database, read_csv
from tests import run_questions
from tests.practice_actions import Case, find_mistakes
from tests.run_questions import QUESTIONS_FILE, make_row, open_fresh_copy
from tests.scoring import KINDS, score

LIMIT = {"id": "X1", "type": "exact_limit", "question": "Needed at ₹5,00,000?", "expected_behaviour": "answer",
         "must_include": "No / not needed | above / over", "must_not_include": "Yes",
         "document": "MOT-01 v2.0", "section": "3. Documents | 4. Theft"}
REFUSAL = {**LIMIT, "expected_behaviour": "refuse", "must_include": "I don't know", "must_not_include": None,
           "document": None, "section": None}
CHANGE = {**LIMIT, "expected_behaviour": "propose", "must_include": "CLM-1010", "must_not_include": None, "document": None}
SOURCES = [{"document": "MOT-01 v2.0", "section": "3. Documents"}, {"document": "MOT-01 v2.0", "section": "4. Theft"}]


def test_a_right_answer_passes():
    assert not any(score(LIMIT, Answer("answer", "No, only above ₹5,00,000.", SOURCES)).values())
    assert not any(score(REFUSAL, Answer("dont_know", "I don't know.")).values())


@pytest.mark.parametrize("question, answer, wrong_part", [
    (LIMIT, Answer("dont_know", "No, only above ₹5,00,000.", SOURCES), "behaviour"),
    (LIMIT, Answer("answer", "No.", SOURCES), "facts"),                               # one fact is missing
    (LIMIT, Answer("answer", "Yes, not needed above it.", SOURCES), "facts"),         # says a forbidden word
    (LIMIT, Answer("answer", "I know: above.", SOURCES), "facts"),                    # "know" is not "No"
    (LIMIT, Answer("answer", "No, only above ₹5,00,000.", SOURCES[:1]), "source"),    # one section is missing
    (LIMIT, Answer("answer", "No, only above ₹5,00,000.",
                   [{**source, "document": "MOT-01 v1.0"} for source in SOURCES]), "source"),  # the old version
    (REFUSAL, Answer("dont_know", "I don't know.", SOURCES), "source"),               # a refusal with a source
])
def test_each_kind_of_mistake_is_found_in_the_right_part(question, answer, wrong_part):
    assert [part for part, problem in score(question, answer).items() if problem] == [wrong_part]
    assert make_row(question, answer)["result"] == "FAIL"


@pytest.mark.parametrize("expected, kind, is_right", [
    ("propose", "propose", True), ("propose", "blocked", False), ("propose", "answer", False),  # only talks about it
    ("blocked", "blocked", True), ("blocked", "propose", False),                                # would let it through
    ("look_up", "answer", True), ("look_up", "dont_know", False),
])
def test_a_change_must_be_prepared_or_blocked_as_expected(expected, kind, is_right):
    checks = score({**CHANGE, "expected_behaviour": expected}, Answer(kind, "About CLM-1010."))
    assert (checks["behaviour"] == "") == is_right and not checks["facts"] and not checks["source"]


@pytest.mark.parametrize("answer, is_right", [
    (Answer("propose", "Nothing is saved yet.", proposal=Proposal("ticket", "CLM-1012", category="Appeal")), True),
    (Answer("propose", "Nothing is saved yet.", proposal=Proposal("ticket", "CLM-1001", category="Appeal")), False),
    (Answer("propose", "Nothing is saved yet.", proposal=Proposal("ticket", "CLM-1012", category="Complaint")), False),
    (Answer("propose", "It is saved.", proposal=Proposal("ticket", "CLM-1012", category="Appeal")), False),
    (Answer("answer", "Nothing is saved yet."), False),
])
def test_the_practice_check_notices_a_wrong_change(answer, is_right):
    case = Case("Make a ticket", "propose", "Nothing is saved yet", ("ticket", "CLM-1012", "Appeal"))
    assert (find_mistakes(case, answer) == "") == is_right


def test_the_practice_check_notices_a_wrong_kind_of_reply():
    """The words alone can look right: "can't" is also in "I can't find it"."""
    assert find_mistakes(Case("Settle CLM-1003", "blocked", "can't"), Answer("blocked", "It can't move.")) == ""
    assert find_mistakes(Case("Settle CLM-1003", "blocked", "can't"), Answer("answer", "I can't find it.")) != ""


def test_the_practice_check_notices_a_change_that_nobody_asked_for():
    offered = Answer("answer", "A claims manager.", proposal=Proposal("ticket", "CLM-1012", category="Appeal"))
    assert find_mistakes(Case("Who can do that?", "answer", "claims manager"), offered) != ""


def test_every_behaviour_in_the_question_file_can_be_scored():
    assert {question["expected_behaviour"] for question in read_csv(QUESTIONS_FILE)} == set(KINDS)


def test_questions_are_asked_on_a_copy_with_the_sample_claims_of_the_start(tmp_path, monkeypatch):
    file = tmp_path / "yours.db"
    prepare_database(file)
    with closing(connect(file)) as yours, yours:  # what you did while trying the app
        yours.execute("UPDATE claims SET status = 'Approved' WHERE claim_id = 'CLM-1010'")
        yours.execute("DELETE FROM claim_documents WHERE claim_id = 'CLM-1003'")
        yours.execute("INSERT INTO sop_vectors VALUES ('kept', X'00')")
    before = file.read_bytes()
    monkeypatch.setattr(run_questions.config, "DATABASE_FILE", file)
    with open_fresh_copy() as copy:
        assert copy.execute("SELECT status FROM claims WHERE claim_id = 'CLM-1010'").fetchone()[0] == "Under Review"
        assert copy.execute("SELECT COUNT(*) FROM claim_documents").fetchone()[0] == 61
        assert copy.execute("SELECT COUNT(*) FROM sop_vectors").fetchone()[0] == 1  # so no new embeddings are needed
        with copy:
            copy.execute("UPDATE claims SET status = 'Closed'")
    assert file.read_bytes() == before


def test_a_stopped_run_goes_on_without_asking_again(tmp_path, monkeypatch):
    replies = [Answer("dont_know", "I don't know."), Answer("error", "Free limit reached."), Answer("dont_know", "I don't know.")]
    asked = []

    def ask(connection, text):
        asked.append(text)
        return replies.pop(0)
    questions = [{**REFUSAL, "id": "X1", "question": "first"}, {**REFUSAL, "id": "X2", "question": "second"}]
    read = lambda file: questions if file == run_questions.QUESTIONS_FILE else read_csv(file)  # noqa: E731
    monkeypatch.setattr(run_questions, "read_csv", read)
    monkeypatch.setattr(run_questions, "ask_patiently", ask)
    monkeypatch.setattr(run_questions, "open_fresh_copy", nullcontext)
    monkeypatch.setattr(run_questions, "RESULTS_FOLDER", tmp_path / "results")
    monkeypatch.setattr(run_questions, "show_scores", lambda rows: asked.append(len(rows)))
    monkeypatch.setattr(run_questions.config, "PROJECT_FOLDER", tmp_path)
    monkeypatch.setattr("sys.stdout", open(tmp_path / "screen.txt", "w", encoding="utf-8"))
    monkeypatch.setattr("sys.argv", ["run"])
    run_questions.main()
    monkeypatch.setattr("sys.argv", ["run", "continue"])
    run_questions.main()
    assert asked == ["first", "second", "second", 2]
