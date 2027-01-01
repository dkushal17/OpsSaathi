"""Checks that the scoring finds wrong answers. It uses no AI.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you change what counts as a right answer in tests/scoring.py.
"""
import pytest

from app.assistant.answer import Answer
from app.database import read_csv
from tests import run_questions
from tests.run_questions import make_row
from tests.scoring import score

LIMIT = {"id": "X1", "type": "exact_limit", "question": "Needed at ₹5,00,000?", "expected_behaviour": "answer",
         "must_include": "No / not needed | above / over", "must_not_include": "Yes",
         "document": "MOT-01 v2.0", "section": "3. Documents | 4. Theft"}
REFUSAL = {**LIMIT, "expected_behaviour": "refuse", "must_include": "I don't know", "must_not_include": None,
           "document": None, "section": None}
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
    monkeypatch.setattr(run_questions, "connect", lambda: open(tmp_path / "unused", "w"))
    monkeypatch.setattr(run_questions, "RESULTS_FOLDER", tmp_path / "results")
    monkeypatch.setattr(run_questions, "show_scores", lambda rows: asked.append(len(rows)))
    monkeypatch.setattr(run_questions.config, "PROJECT_FOLDER", tmp_path)
    monkeypatch.setattr("sys.stdout", open(tmp_path / "screen.txt", "w", encoding="utf-8"))
    monkeypatch.setattr("sys.argv", ["run"])
    run_questions.main()
    monkeypatch.setattr("sys.argv", ["run", "continue"])
    run_questions.main()
    assert asked == ["first", "second", "second", 2]
