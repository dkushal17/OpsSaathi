"""The chat screen: shows answers with their sources, and a card to confirm or cancel a change.

Used by: streamlit_app.py.
Edit here: the text on the screen, the buttons, the example questions, the status colours, or what the sidebar
shows. The main colours, borders and sizes are in .streamlit/config.toml, and the sources in app/ui/sources.py.

Streamlit runs main() again after every click. So the chat is kept in st.session_state, and changes wait
in the database. This file decides nothing: answer.py answers, and only confirm.py saves.
"""
import sqlite3
from contextlib import closing

import streamlit as st

from app.actions.confirm import (SWITCHED_OFF, actions_are_on, cancel_action, confirm_action, save_proposal,
                                 switch_actions, write_log)
from app.actions.permissions import USERS, may, role_of
from app.actions.propose import MANAGERS_ONLY, write_preview
from app.assistant.answer import answer_question, only_words
from app.config import LONGEST_QUESTION, QUESTIONS_PER_SESSION, STAFF_NAME
from app.database import connect, prepare_database, reset_sample_data
from app.ingest.import_sops import import_sops
from app.rules.apply_rules import ASK_MANAGER
from app.rules.load_rules import load_rules
from app.ui.sources import show_sources

EXAMPLES = [
    "What is missing on CLM-1005?",
    "How long do we have to pay an approved claim?",
    "Please approve CLM-1010",
    "Can we pay a claim in cash?",
]
TYPED_YES = {"yes", "y", "confirm", "ok", "okay", "save", "save it"}
YOU_DECIDE = "You are the claims manager, so this is your decision."  # a manager sees this in place of ASK_MANAGER
USE_THE_BUTTON = "Please use the Confirm or Cancel button on the card above. Typing here saves nothing."
AUDIT_LOG = ("SELECT at AS Time, staff_name AS User, role AS Role, what AS Action, claim_id AS Claim, before AS Before, "
             "after AS After, outcome AS Outcome, reason AS Reason FROM audit_log ORDER BY log_id DESC")
STATUS_COLORS = {"Registered": "gray", "Documents Pending": "orange", "Under Review": "blue", "Approved": "green",
                 "Settled": "green", "Rejected": "red", "Closed": "gray", "Open": "orange"}  # Open is for tickets
CARD_LABELS = {"Claim", "Category", "Description", "New status", "Note"}
LIMIT_REACHED = "You have reached the question limit of this demo session. Reload the page to start again."
TABLES = {
    "Claims": ("SELECT claim_id AS Claim, status AS Status, customer_name AS Customer, "
               "REPLACE(claim_type, '_', ' ') AS Type, amount AS 'Amount (₹)' FROM claims ORDER BY claim_id"),
    "Tickets": ("SELECT ticket_id AS Ticket, claim_id AS Claim, category AS Category, status AS Status, "
                "description AS Description, created_by AS 'Created by' FROM tickets ORDER BY ticket_id"),
    "Questions for the manager": ("SELECT question AS Question, asked_by AS 'Asked by', asked_date AS Date "
                                  "FROM manager_questions ORDER BY question_id"),
}


def main() -> None:
    st.set_page_config(page_title="OpsSaathi", page_icon="📋")
    st.title("OpsSaathi")
    st.caption("Answers from the claims SOPs, with sources. Every change needs your confirmation.")
    st.divider()
    try:
        prepare()
    except ValueError as problem:  # an approved rule no longer matches its SOP
        st.error(str(problem))
        st.stop()
    messages = st.session_state.setdefault("messages", [])
    with closing(connect()) as connection:
        show_sidebar(connection)
        for number, message in enumerate(messages):
            show_message(connection, number, message)
        question = read_question(messages)
        if question:
            show_question(question)
            with st.spinner("Checking the SOPs and claims..."):
                messages += reply(connection, question, messages)
            st.rerun()  # so that the new card and the sidebar are drawn from what is saved


@st.cache_resource(show_spinner="Reading the SOPs...")
def prepare() -> None:
    """Runs once when the app starts, not after every click."""
    prepare_database()
    with closing(connect()) as connection:
        import_sops(connection)
        load_rules(connection)


def read_question(messages: list[dict]) -> str | None:
    """What staff typed, or the example they clicked."""
    asked = sum(message["who"] == "Staff" for message in messages)
    clicked = None
    if not messages:
        st.write("Ask about an SOP or a claim, or try one of these:")
        columns = st.columns(2)
        for number, example in enumerate(EXAMPLES):
            if columns[number % 2].button(example, width="stretch"):
                clicked = example
    if asked >= QUESTIONS_PER_SESSION:
        st.info(LIMIT_REACHED)
    typed = st.chat_input("Your question", max_chars=LONGEST_QUESTION, disabled=asked >= QUESTIONS_PER_SESSION)
    return (typed or clicked or "").strip() or None


def reply(connection: sqlite3.Connection, question: str, messages: list[dict]) -> list[dict]:
    """Answer one message. Returns it and the answer, ready to show."""
    asked = {"who": "Staff", "text": question}
    waiting = [message for message in messages if message.get("state") == "waiting"]
    if waiting and only_words(question) in TYPED_YES:  # the AI would only prepare the same change again
        return [asked, {"who": "Assistant", "text": USE_THE_BUTTON}]
    answer = answer_question(connection, question, [(message["who"], message["text"]) for message in messages])
    obstacle = find_personal_obstacle(connection, answer.proposal.kind) if answer.proposal else ""
    if obstacle and answer.kind == "propose":
        return [asked, {"who": "Assistant", "text": f"{obstacle} Nothing was prepared.", "sources": answer.sources}]
    answered = {"who": "Assistant", "text": answer.text, "sources": answer.sources, "is_error": answer.kind == "error"}
    if answer.proposal and not obstacle:
        # The preview has the customer's name, so it is kept apart from the text, which the AI reads later.
        answered |= {"state": "waiting", "preview": write_preview(connection, answer.proposal),
                     "action_id": save_proposal(connection, answer.proposal, current_user())}
    return [asked, answered]


def find_personal_obstacle(connection: sqlite3.Connection, kind: str) -> str:
    """Why this user can't confirm such a change now. Empty if they can. confirm.py checks it again on the click."""
    if not actions_are_on(connection):
        return SWITCHED_OFF
    if not may(current_user(), kind):
        return f"{MANAGERS_ONLY} You are signed in as {role_of(current_user())}."
    if kind == "manager_question" and role_of(current_user()) == "manager":  # nobody sends a question to themselves
        return YOU_DECIDE
    return ""


def current_user() -> str:
    """From the selector in the sidebar, never from the chat."""
    return st.session_state.get("user", STAFF_NAME)


def show_question(text: str) -> None:
    """On the right, so that questions and answers are easy to tell apart."""
    with st.container(horizontal_alignment="right"):
        with st.chat_message("user", avatar=":material/person:", width="content"):
            st.text(text)  # exactly as typed, without formatting


def show_message(connection: sqlite3.Connection, number: int, message: dict) -> None:
    if message["who"] == "Staff":
        show_question(message["text"])
        return
    text = message["text"]
    if role_of(current_user()) == "manager":  # only on the screen: the text that the AI reads later stays the same
        text = text.replace(ASK_MANAGER, YOU_DECIDE)
    if message.get("is_error"):
        st.error(text)
    else:
        st.markdown(text.replace("\n", "  \n"))  # two spaces keep the line break
    show_sources(connection, message.get("sources", []))
    if message.get("state") == "waiting":
        show_card(number, message)


def show_card(number: int, message: dict) -> None:
    """The preview and the two buttons. The AI has finished by now, so it can't click them."""
    with st.container(border=True, gap="xsmall"):
        st.markdown("**Please check before you confirm. Nothing is saved yet.**")
        for line in message["preview"].splitlines():
            label, _, value = line.partition(": ")
            if label in CARD_LABELS:
                left, right = st.columns([1, 4], vertical_alignment="center")
                left.caption(label)
                right.text(value)
            else:
                st.text(line)  # the heading, or a question for the manager
        left, right, _ = st.columns([1, 1, 3])  # the empty third column keeps the buttons side by side
        left.button("Confirm", key=f"confirm_{number}", type="primary", width="stretch", on_click=decide, args=(message, True))
        right.button("Cancel", key=f"cancel_{number}", width="stretch", on_click=decide, args=(message, False))


def decide(message: dict, is_yes: bool) -> None:
    """Runs on a click. A second click changes nothing, because confirm.py accepts only the first one."""
    with closing(connect()) as connection:
        act = confirm_action if is_yes else cancel_action
        result = act(connection, message["action_id"], current_user())
    message["state"] = "closed"
    text = message["text"].replace(" Nothing is saved yet.", "")  # no longer true after Confirm
    message["text"] = f"{text}\n\n{'✅ ' if result.saved else ''}{result.text}"


def show_sidebar(connection: sqlite3.Connection) -> None:
    """Who you are, and what is in the database, so that a confirmed change can be seen."""
    with st.sidebar:
        st.subheader(":green[:material/assignment:] OpsSaathi")
        st.selectbox("Demo user (not a real login)", USERS, index=list(USERS).index(STAFF_NAME), key="user",
                     on_change=clear_chat)
        st.caption("All names, claims and SOPs are invented. Don't type real customer data.")
        for title, query in TABLES.items():
            with st.expander(title, expanded=title == "Claims"):
                show_table(connection, query)
        if may(current_user(), "see_log"):
            with st.expander("Audit log"):
                show_table(connection, AUDIT_LOG)
        is_on = actions_are_on(connection)
        if not is_on:
            st.warning(SWITCHED_OFF)
        if may(current_user(), "switch_actions"):
            st.button("Switch all changes off" if is_on else "Switch changes on again", on_click=switch, args=(not is_on,),
                      width="stretch")
        with st.popover("Reset demo data", width="stretch"):
            st.write("Brings back the sample claims and tickets, for everyone who uses this demo now.")
            st.button("Yes, reset", on_click=reset)


def show_table(connection: sqlite3.Connection, query: str) -> None:
    rows = [dict(row) for row in connection.execute(query)]
    for row in rows:
        if "Status" in row:
            row["Status"] = [row["Status"]]  # Streamlit draws coloured labels only for a list
    labels = st.column_config.MultiselectColumn(options=list(STATUS_COLORS), color=list(STATUS_COLORS.values()))
    st.dataframe(rows, hide_index=True, column_config={"Status": labels}, height=215 if len(rows) > 5 else "auto")


def switch(is_on: bool) -> None:
    with closing(connect()) as connection:
        switch_actions(connection, is_on, current_user())


def clear_chat() -> None:
    """Another user must not see the chat or the open cards of the one before."""
    st.session_state.messages = []


def reset() -> None:
    with closing(connect()) as connection:
        write_log(connection, current_user(), "reset_demo_data", "done")  # saved together with the reset below
        reset_sample_data(connection)
    clear_chat()
