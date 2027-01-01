"""Ask questions and confirm changes in the terminal. The chat screen takes over in Stage 5.

Chat, with follow-up questions: .venv\\Scripts\\python -m app.terminal
Ask one question: .venv\\Scripts\\python -m app.terminal "What is missing on CLM-1005?"
Edit here: what is printed, or which word confirms a change.

This file is not in app/assistant/ on purpose. It uses confirm.py, and the assistant never may.
"""
import sqlite3
import sys
from contextlib import closing

from app.actions.confirm import cancel_action, confirm_action, save_proposal
from app.actions.propose import Proposal, write_preview
from app.assistant.answer import Answer, answer_question
from app.config import STAFF_NAME
from app.database import connect, prepare_database


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    prepare_database()  # adds new tables to an older database. What is saved there stays
    with closing(connect()) as connection:
        if len(sys.argv) > 1:
            reply(connection, " ".join(sys.argv[1:]), [])
            return
        earlier = []
        while question := input("\nYour question (Enter to stop): ").strip():
            text = reply(connection, question, earlier)
            earlier += [("Staff", question), ("Assistant", text)]


def reply(connection: sqlite3.Connection, question: str, earlier: list[tuple[str, str]]) -> str:
    """Answer one message. Returns what the AI may read later, so without the preview: it has the customer's name."""
    answer = answer_question(connection, question, earlier)
    show(answer)
    if answer.proposal is None:
        return answer.text
    return f"{answer.text}\n{ask_to_confirm(connection, answer.proposal)}"


def ask_to_confirm(connection: sqlite3.Connection, proposal: Proposal) -> str:
    """Show the preview and wait for the person. The AI has finished by now, so it can't answer for them."""
    action_id = save_proposal(connection, proposal, STAFF_NAME)
    print(f"\n{write_preview(connection, proposal)}\n")
    typed = input("Type yes to save this, or press Enter to cancel: ")
    decide = confirm_action if typed.strip().lower() == "yes" else cancel_action
    result = decide(connection, action_id, STAFF_NAME)
    print(f"\n{result.text}")
    return result.text


def show(answer: Answer) -> None:
    print(f"\n{answer.text}")
    for source in answer.sources:
        print(f"  Source: {source['document']}, {source['section']}")
    if answer.reason:
        print(f"  (Reason: {answer.reason})")


if __name__ == "__main__":
    main()
