"""Answers one staff question, from start to finish.

Used by: you, in the terminal; the chat screen in Stage 5.
Edit here: the order of the steps, the greeting, or the "I don't know" messages.

The AI is called at most twice: once to choose a tool and once to write an answer.

Ask one question: .venv\\Scripts\\python -m app.assistant.answer "My question"
Or chat, with follow-up questions: .venv\\Scripts\\python -m app.assistant.answer
"""
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date

from app.assistant.check_answer import describe_older_version, find_problem
from app.assistant.llm import AIError, choose_tools, write_json
from app.assistant.prompts import ANSWER_FIELDS, CHOOSE_TOOL, WRITE_ANSWER
from app.assistant.tools import find_limits, list_tools, run_limit_tool
from app.database import connect
from app.rules.apply_rules import ASK_MANAGER, RuleAnswer
from app.search.search import search

DONT_KNOW_CLAIMS = f"I don't know. The SOPs do not cover this. {ASK_MANAGER}"
DONT_KNOW_OTHER = "I don't know. This is not covered by the claims SOPs."
GREETINGS = {"hi", "hii", "hello", "hey", "namaste", "good morning", "good afternoon", "good evening"}
WELCOME = ("Hello! I answer questions about the claims SOPs, such as documents, time limits and tickets. "
           "What would you like to know?")


@dataclass
class Answer:
    """kind is "answer", "ask" (details are missing), "dont_know" or "error"."""
    kind: str
    text: str
    sources: list[dict] = field(default_factory=list)  # each has a document and section
    reason: str = ""  # why it is "dont_know", for tests and logs, not for staff


def answer_question(connection: sqlite3.Connection, question: str, earlier: list[tuple[str, str]] = ()) -> Answer:
    """earlier holds the messages before this one, such as [("Staff", "..."), ("Assistant", "...")]."""
    if not question.strip():
        return Answer("ask", "Please type a question.")
    if question.lower().strip(" .,!?") in GREETINGS:  # only a greeting, so no AI call is needed
        return Answer("ask", WELCOME)
    messages = [*earlier, ("Staff", question)]
    conversation = "\n".join(f"{who}: {text}" for who, text in messages)
    staff_text = "\n".join(text for who, text in messages if who == "Staff")
    try:
        instructions = CHOOSE_TOOL.format(today=date.today().isoformat())
        choices = choose_tools(instructions, conversation, list_tools(connection))
        return run_choices(connection, choices, question, staff_text)
    except AIError as error:
        return Answer("error", str(error))


def run_choices(connection: sqlite3.Connection, choices: list[tuple[str, dict]], question: str,
                staff_text: str) -> Answer:
    """Limits are answered by code. Everything else is searched and written by the AI."""
    limits = [(name, details) for name, details in choices if name != "search_sops"]
    searches = [details for name, details in choices if name == "search_sops"]
    parts = []
    for name, details in limits:
        result = run_limit_tool(connection, name, details, staff_text)
        if result.kind == "ask":
            return join_parts(connection, [from_rules(result)])
        parts.append(from_rules(result))
    if searches or not parts:
        query = " ".join(details.get("query") or "" for details in searches).strip() or question
        if not limits and query != question:
            query = f"{question}\n{query}"  # the AI sometimes drops a part when it rewrites a question
        about_claims = not searches or any(details.get("topic") != "something else" for details in searches)
        belief = " ".join(details.get("belief") or "" for details in searches).strip()
        parts.append(answer_from_sops(connection, query, staff_text, about_claims, belief))
    return join_parts(connection, parts)


def answer_from_sops(connection: sqlite3.Connection, query: str, staff_text: str, about_claims: bool,
                     belief: str = "") -> Answer:
    """Search, let the AI write an answer from what was found, then check it."""
    dont_know = DONT_KNOW_CLAIMS if about_claims else DONT_KNOW_OTHER
    sections = search(connection, query)
    if not sections:
        return Answer("dont_know", dont_know, reason="nothing similar was found")
    numbered = "\n\n".join(
        f"[{number}] {s['document']} {s['sop_name']}, {s['section']}\n{s['text']}"
        for number, s in enumerate(sections, start=1)
    )
    question = f"Question: {query}" + (f"\nStaff believe: {belief}" if belief else "")
    reply = write_json(WRITE_ANSWER, f"{question}\n\nSOP sections:\n{numbered}", ANSWER_FIELDS)
    if reply.get("can_answer") is not True:
        return Answer("dont_know", dont_know, reason="the sections do not answer it")
    answer, source_numbers = reply.get("answer") or "", reply.get("source_numbers") or []
    problem = find_problem(answer, source_numbers, sections, f"{staff_text} {query}")
    if problem:
        return Answer("dont_know", dont_know, reason=problem)
    cited = [sections[number - 1] for number in source_numbers]
    limits = find_limits(connection, cited, query, belief)
    if limits:  # the AI may have compared an amount or days itself. Only code may do that
        return from_rules(limits)
    return Answer("answer", answer.strip(), cited)


def from_rules(result: RuleAnswer) -> Answer:
    """Turn an answer from the approved rules into an answer for staff."""
    return Answer("dont_know" if result.kind == "cannot_check" else result.kind, result.text, result.sources)


def join_parts(connection: sqlite3.Connection, parts: list[Answer]) -> Answer:
    """Make one answer, with each source once and a note if an older SOP said something else."""
    sources = list(dict.fromkeys((s["document"], s["section"]) for part in parts for s in part.sources))
    sources = [{"document": document, "section": section} for document, section in sources]
    notes = [note for source in sources if (note := describe_older_version(connection, source))]
    kinds = [part.kind for part in parts]
    kind = next(kind for kind in ("ask", "answer", "dont_know") if kind in kinds)
    text = "\n\n".join([part.text for part in parts] + notes)
    return Answer(kind, text, sources, "; ".join(part.reason for part in parts if part.reason))


def show(answer: Answer) -> None:
    print(f"\n{answer.text}")
    for source in answer.sources:
        print(f"  Source: {source['document']}, {source['section']}")
    if answer.reason:
        print(f"  (Reason: {answer.reason})")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with closing(connect()) as opened:
        if len(sys.argv) > 1:
            show(answer_question(opened, " ".join(sys.argv[1:])))
        else:
            history = []
            while text := input("\nYour question (Enter to stop): ").strip():
                result = answer_question(opened, text, history)
                show(result)
                history += [("Staff", text), ("Assistant", result.text)]
