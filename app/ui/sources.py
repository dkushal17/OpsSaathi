"""Shows the sources under an answer. A click on one opens the exact SOP text, so that staff can check the answer.

Used by: app/ui/chat.py.
Edit here: how a source looks, or what is shown when it is opened.

The text comes from the database, never from the AI.
"""
import sqlite3

import streamlit as st


def show_sources(connection: sqlite3.Connection, sources: list[dict]) -> None:
    with st.container(horizontal=True, gap="small"):
        for source in sources:
            name = f"{source['document']}, {source['section']}"
            section = read_section(connection, source)
            if section is None:  # show the source anyway, just without text
                st.badge(name, color="gray")
                continue
            with st.popover(name, icon=":material/description:", size="small"):
                st.caption(f"{section['status'].capitalize()} SOP, effective from {section['effective_date']}")
                st.text(section["text"])  # exactly as in the SOP, without formatting


def read_section(connection: sqlite3.Connection, source: dict) -> dict | None:
    """The saved SOP section. None if it is not found, or if it is for managers only."""
    row = connection.execute(
        "SELECT text, status, effective_date FROM sop_sections WHERE document = ? AND section = ? AND access = 'All staff'",
        (source["document"], source["section"])).fetchone()
    return dict(row) if row else None
