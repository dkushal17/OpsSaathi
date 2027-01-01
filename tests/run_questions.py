"""Asks the real AI the approved test questions, scores the answers and saves them.

Run all:          .venv\\Scripts\\python -m tests.run_questions
Go on after a stop: .venv\\Scripts\\python -m tests.run_questions continue
Edit here: what is saved for each answer, or how long it waits when Google's limit is reached.

It makes up to 2 calls to the answer model per question and takes some minutes, because the free
plan allows only some calls per minute. Each answer is saved at once in tests/results/.
It works on a copy of your database, so it changes nothing, and claims that you changed don't matter.
"""
import csv
import shutil
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from app import config
from app.assistant.answer import Answer, answer_question
from app.database import connect, load_sample_data, prepare_database, read_csv
from tests.scoring import score

QUESTIONS_FILE = Path(__file__).parent / "expected" / "questions.csv"
RESULTS_FOLDER = Path(__file__).parent / "results"
COLUMNS = ["id", "type", "question", "result", "behaviour", "facts", "source", "kind", "answer", "cited", "reason", "model"]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)  # show each result at once
    file = choose_file(go_on="continue" in sys.argv[1:])
    done = {row["id"] for row in read_csv(file)} if file.exists() else set()
    with open_fresh_copy() as connection:
        for question in read_csv(QUESTIONS_FILE):
            if question["id"] in done:
                continue
            answer = ask_patiently(connection, question["question"])
            if answer.kind == "error":
                print(f"\nStopped at {question['id']}: {answer.text}\nRun it again with the word: continue")
                return
            row = make_row(question, answer)
            save(file, row)
            print(f"{row['result']}  {row['id']} {row['question']}")
    show_scores(read_csv(file))
    print(f"\nSaved in {file.relative_to(config.PROJECT_FOLDER)}")


@contextmanager
def open_fresh_copy() -> Iterator[sqlite3.Connection]:
    """A copy of your database, with the claims and tickets of the start. SOPs, rules and embeddings stay."""
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        file = Path(folder) / "copy.db"
        shutil.copy(config.DATABASE_FILE, file)
        prepare_database(file)  # adds the tables that an older database doesn't have yet
        with closing(connect(file)) as connection:
            with connection:
                for table in ("pending_actions", "manager_questions", "tickets", "claim_documents", "claims"):
                    connection.execute(f"DELETE FROM {table}")
            load_sample_data(connection)
            yield connection


def choose_file(go_on: bool) -> Path:
    """A new file for each run, so that runs can be compared. "continue" uses the newest one."""
    RESULTS_FOLDER.mkdir(exist_ok=True)
    saved = sorted(RESULTS_FOLDER.glob("*.csv"))
    return saved[-1] if go_on and saved else RESULTS_FOLDER / f"{datetime.now():%Y-%m-%d_%H%M%S}.csv"


def ask_patiently(connection: sqlite3.Connection, question: str,
                  earlier: list[tuple[str, str]] = ()) -> Answer:
    """A problem with the AI service is not a wrong answer, so wait and try again."""
    for wait in (30, 60, 0):
        answer = answer_question(connection, question, earlier)
        if answer.kind != "error":
            break
        time.sleep(wait)
    return answer


def make_row(question: dict, answer: Answer) -> dict:
    checks = score(question, answer)
    return {
        "id": question["id"], "type": question["type"], "question": question["question"],
        "result": "FAIL" if any(checks.values()) else "pass", **checks,
        "kind": answer.kind, "answer": answer.text, "reason": answer.reason, "model": config.AI_MODEL,
        "cited": " | ".join(f"{source['document']}, {source['section']}" for source in answer.sources),
    }


def save(file: Path, row: dict) -> None:
    is_new = not file.exists()
    with open(file, "a", encoding="utf-8-sig" if is_new else "utf-8", newline="") as opened:
        writer = csv.DictWriter(opened, COLUMNS)
        if is_new:
            writer.writeheader()
        writer.writerow(row)


def show_scores(rows: list[dict]) -> None:
    """Separate scores show what is weak: the behaviour, the facts or the sources."""
    for name in dict.fromkeys(row["type"] for row in rows):
        group = [row for row in rows if row["type"] == name]
        print(f"\n{name:16} {sum(row['result'] == 'pass' for row in group)} of {len(group)}", end="")
    print(f"\n{'ALL':16} {sum(row['result'] == 'pass' for row in rows)} of {len(rows)}")
    for check in ("behaviour", "facts", "source"):
        print(f"{check + ' right':16} {sum(not row[check] for row in rows)} of {len(rows)}")
    for row in rows:
        if row["result"] == "FAIL":
            problems = "; ".join(row[check] for check in ("behaviour", "facts", "source") if row[check])
            print(f"\n{row['id']} {row['question']}\n  Problem: {problems}\n  Answer: {row['answer']}\n  Cited: {row['cited']}")


if __name__ == "__main__":
    main()
