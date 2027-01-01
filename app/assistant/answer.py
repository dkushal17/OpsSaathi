"""Answers one staff message, from start to finish. It can prepare a change, but it never saves one.

Used by: app/terminal.py; the chat screen in Stage 5.
Edit here: the order of the steps, the replies to "hi" and "ok", or the "I don't know" messages.

The AI is called at most twice: once to choose a tool and once to write an answer.
"""
import sqlite3
from dataclasses import dataclass, field
from datetime import date

from app.actions.propose import ActionAnswer, Proposal, propose_question
from app.assistant.check_answer import describe_older_version, find_problem
from app.assistant.llm import AIError, choose_tools, write_json
from app.assistant.prompts import ANSWER_FIELDS, CHOOSE_TOOL, WRITE_ANSWER
from app.assistant.run_tools import find_left_out_claims, find_limits, run_claim_tool, run_limit_tool
from app.assistant.tools import CHANGE_TOOLS, CLAIM_TOOLS, list_tools
from app.rules.apply_rules import ASK_MANAGER, RuleAnswer
from app.search.search import search

DONT_KNOW_CLAIMS = f"I don't know. The SOPs do not cover this. {ASK_MANAGER}"
DONT_KNOW_OTHER = "I don't know. This is not covered by the claims SOPs."
GREETINGS = {"hi", "hii", "hello", "hey", "namaste", "good morning", "good afternoon", "good evening"}
WELCOME = ("Hello! I can answer questions about the claims SOPs, look up a claim, and prepare a ticket "
           "or a status change. What would you like to do?")
SHORT_REPLIES = {"ok", "okay", "no", "cancel", "stop", "thanks", "thank you", "bye"}
WHAT_NEXT = "Okay. What would you like to do next?"
ONE_CHANGE = "I can prepare one change at a time. Which one should I prepare first?"


@dataclass
class Answer:
    """kind is "answer", "ask" (details are missing), "dont_know", "error",
    "propose" (a change is ready to confirm) or "blocked" (the change is not allowed)."""
    kind: str
    text: str
    sources: list[dict] = field(default_factory=list)  # each has a document and section
    reason: str = ""  # why it is "dont_know", for tests and logs, not for staff
    proposal: Proposal | None = None  # what a person can confirm. Nothing is saved yet
    about_one_claim: bool = False  # then no note about older SOPs is added


def answer_question(connection: sqlite3.Connection, question: str, earlier: list[tuple[str, str]] = ()) -> Answer:
    """earlier holds the messages before this one, such as [("Staff", "..."), ("Assistant", "...")]."""
    if not question.strip():
        return Answer("ask", "Please type a question.")
    if only_words(question) in GREETINGS:  # only a greeting, so no AI call is needed
        return Answer("ask", WELCOME)
    if only_words(question) in SHORT_REPLIES:  # the AI must pick a tool, so "no" could prepare a change
        return Answer("ask", WHAT_NEXT)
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
    """Code handles limits, claims and changes. Everything else is searched and written by the AI."""
    by_code = [(name, details) for name, details in choices if name != "search_sops"]
    searches = [details for name, details in choices if name == "search_sops"]
    if sum(name in CHANGE_TOOLS for name, _ in by_code) > 1:
        return Answer("ask", ONE_CHANGE)
    parts = []
    for name, details in by_code:
        if name in CLAIM_TOOLS:
            part = from_claim(run_claim_tool(connection, name, details, question, staff_text))
        else:
            part = from_rules(run_limit_tool(connection, name, details, question, staff_text))
        if part.kind == "ask":
            return join_parts(connection, [part])
        parts.append(part)
    if left_out := find_left_out_claims(by_code, question):
        text = f"Not covered yet: {', '.join(left_out)}. Please ask in a separate message."
        parts.append(Answer("answer", text, about_one_claim=True))
    in_full = " ".join(details.get("query") or "" for details in searches).strip() or question  # as the AI wrote it
    same = only_words(in_full) == only_words(question)
    if searches or not parts:
        # The AI sometimes drops a part when it rewrites a question, so staff's own words are sent along.
        query = in_full if same or by_code else f"{question}\n{in_full}"
        about_claims = not searches or any(details.get("topic") != "something else" for details in searches)
        belief = " ".join(details.get("belief") or "" for details in searches).strip()
        parts.append(answer_from_sops(connection, query, staff_text, about_claims, belief))
    answer = join_parts(connection, parts)
    if ASK_MANAGER in answer.text and answer.proposal is None:  # so staff can send the question right away
        follow_up = question != staff_text and not same  # "And for a truck?" alone would mean nothing to the manager
        answer.proposal = propose_question(f"{question} (in full: {in_full})" if follow_up else question)
    return answer


def only_words(text: str) -> str:
    """Without capitals and punctuation, so that "Hello!" and "hello" are the same message."""
    return text.lower().strip(" .,!?")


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


def from_claim(result: RuleAnswer | ActionAnswer) -> Answer:
    """Turn a claim lookup or a prepared change into an answer for staff."""
    proposal = result.proposal if isinstance(result, ActionAnswer) else None
    return Answer(result.kind, result.text, result.sources, proposal=proposal, about_one_claim=True)


def join_parts(connection: sqlite3.Connection, parts: list[Answer]) -> Answer:
    """Make one answer, with each source once and a note if an older SOP said something else.

    Replies about one claim get no such note. Staff didn't ask about the rule, so it would only distract.
    """
    notes = [note for source in collect_sources([part for part in parts if not part.about_one_claim])
             if (note := describe_older_version(connection, source))]
    text = "\n\n".join([part.text for part in parts] + notes)
    kinds = [part.kind for part in parts]
    kind = next(kind for kind in ("propose", "ask", "blocked", "answer", "dont_know") if kind in kinds)
    reason = "; ".join(part.reason for part in parts if part.reason)
    proposal = next((part.proposal for part in parts if part.proposal), None)
    return Answer(kind, text, collect_sources(parts), reason, proposal)


def collect_sources(parts: list[Answer]) -> list[dict]:
    """Every source of these parts, each once."""
    pairs = dict.fromkeys((source["document"], source["section"]) for part in parts for source in part.sources)
    return [{"document": document, "section": section} for document, section in pairs]
