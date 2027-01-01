"""Checks that only a person's yes saves something. The AI and the keyboard are pretend ones.

Run with: .venv\\Scripts\\python -m pytest tests/unit/test_terminal.py
Edit here: when you change what the terminal prints, or which word confirms a change.
"""
import shutil
from contextlib import closing

import pytest

from app import database, terminal
from app.actions.propose import Proposal
from app.assistant import answer
from app.assistant.answer import Answer
from app.database import connect, prepare_database
from app.ingest.import_sops import import_sops
from app.rules.load_rules import load_rules

TICKET = Answer("propose", "Ready to confirm: a ticket.", proposal=Proposal(
    "ticket", "CLM-1006", category="Payment issue", description="The customer has not been paid."))
PLAIN = Answer("answer", "After 30 days.", [{"document": "STS-01 v1.0", "section": "4. Reminders"}])


@pytest.fixture(scope="module")
def prepared_file(tmp_path_factory):
    file = tmp_path_factory.mktemp("terminal") / "test.db"
    prepare_database(file)
    with closing(connect(file)) as opened:
        import_sops(opened)
        load_rules(opened)
    return file


@pytest.fixture
def file(prepared_file, tmp_path):
    return shutil.copy(prepared_file, tmp_path / "copy.db")


@pytest.fixture
def type_in(file, monkeypatch, capsys):
    """Runs the terminal and types these lines. Gives back the text on the screen."""
    def run(*lines, command=()):
        typed = iter(lines)
        monkeypatch.setattr("builtins.input", lambda prompt: print(prompt) or next(typed))
        monkeypatch.setattr("sys.argv", ["terminal", *command])
        monkeypatch.setattr(terminal, "connect", lambda: connect(file))
        monkeypatch.setattr(terminal, "prepare_database", lambda: prepare_database(file))
        terminal.main()
        return capsys.readouterr().out
    return run


@pytest.fixture
def ai(monkeypatch):
    """The pretend assistant. Put its answers in ai["answers"]. ai["seen"] holds the messages it was sent."""
    plan = {"answers": [], "seen": []}

    def answer_question(connection, question, earlier):
        plan["seen"].append([*earlier, ("Staff", question)])
        return plan["answers"].pop(0)
    monkeypatch.setattr(terminal, "answer_question", answer_question)
    return plan


def read(file, sql):
    with closing(connect(file)) as opened:
        return [tuple(row) for row in opened.execute(sql)]


@pytest.mark.parametrize("word", ["yes", " YES "])
def test_yes_saves_the_change(type_in, ai, file, word):
    ai["answers"] = [TICKET]
    assert "Ticket TKT-505 was created for CLM-1006." in type_in("Log a ticket", word, "")
    assert read(file, "SELECT claim_id, created_by FROM tickets WHERE ticket_id = 'TKT-505'") == [("CLM-1006", "manager_1")]


@pytest.mark.parametrize("word", ["", "no", "y", "ok", "yes please", "confirm"])
def test_anything_else_cancels(type_in, ai, file, word):
    ai["answers"] = [TICKET]
    assert "Nothing was changed" in type_in("Log a ticket", word, "")
    assert len(read(file, "SELECT * FROM tickets")) == 4
    assert read(file, "SELECT state FROM pending_actions") == [("cancelled",)]


def test_the_person_sees_the_preview_before_the_question(type_in, ai):
    ai["answers"] = [TICKET]
    screen = type_in("Log a ticket", "no", "")
    assert screen.index("Ready to confirm") < screen.index("Anil Deshmukh") < screen.index("Type yes")


def test_the_ai_is_told_the_result_but_never_the_name(type_in, ai):
    ai["answers"] = [TICKET, PLAIN]
    type_in("Log a ticket", "yes", "When do we close a claim?", "")
    sent = str(ai["seen"][1])
    assert "Log a ticket" in sent and "TKT-505" in sent and "Anil" not in sent


def test_a_plain_answer_shows_its_source_and_asks_nothing(type_in, ai, file):
    ai["answers"] = [PLAIN]
    screen = type_in("When do we close a claim?", "")
    assert "After 30 days.\n  Source: STS-01 v1.0, 4. Reminders" in screen and "Type yes" not in screen
    assert read(file, "SELECT * FROM pending_actions") == []


def test_one_question_can_be_given_with_the_command(type_in, ai):
    ai["answers"] = [TICKET]
    assert "TKT-505" in type_in("yes", command=["Log", "a", "ticket"])
    assert ai["seen"] == [[("Staff", "Log a ticket")]]


def test_the_whole_way_from_the_ai_to_the_database(type_in, file, monkeypatch):
    """Here only the AI's choice is pretended. Everything else is the real code."""
    monkeypatch.setattr(answer, "choose_tools", lambda *_: [
        ("propose_status_update", {"claim_id": "CLM-1010", "new_status": "Approved"})])
    screen = type_in("Please approve CLM-1010", "yes", "")
    assert "CLM-1010 moved from Under Review to Approved." in screen
    assert read(file, "SELECT status FROM claims WHERE claim_id = 'CLM-1010'") == [("Approved",)]


def test_an_older_database_gets_the_new_tables_and_keeps_its_data(type_in, ai, file, monkeypatch):
    file.unlink()
    with monkeypatch.context() as before_stage_4:
        before_stage_4.setattr(database, "MIGRATIONS", database.MIGRATIONS[:4])
        prepare_database(file)
    with closing(connect(file)) as opened, opened:
        opened.execute("UPDATE claims SET status = 'Settled' WHERE claim_id = 'CLM-1006'")
    ai["answers"] = [TICKET]
    assert "TKT-505" in type_in("Log a ticket", "yes", "")
    assert read(file, "SELECT status FROM claims WHERE claim_id = 'CLM-1006'") == [("Settled",)]
