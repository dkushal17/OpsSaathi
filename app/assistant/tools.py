"""The tools the AI can choose from, and how they are described to it. None of them saves anything.

Used by: app/assistant/answer.py and run_tools.py.
Edit here: to add a tool, or to change the details the AI must give for one.

The AI only names a tool and its details. What happens then is in run_tools.py.
"""
import sqlite3

from app.actions.find_claim import find_section
from app.actions.propose import TICKET_CATEGORIES
from app.actions.status_rules import ALLOWED_CHANGES
from app.rules.check_rules import CLAIM_TYPES, split_list

NUMBER_OF_DAYS = "the number of days allowed"
IS_IT_ENOUGH = "is it enough"
NOT_CLEAR = "not clear"
CHANGE_TOOLS = ("propose_ticket", "propose_status_update")
CLAIM_TOOLS = ("get_claim_status", *CHANGE_TOOLS)

CLAIM_TYPES_FIELD = {"type": "array", "items": {"type": "string", "enum": sorted(CLAIM_TYPES)}}
BELIEF_FIELD = {"type": "string", "description": "A general rule that staff heard or believe, only if they ask "
                                                 "whether it is right. Otherwise leave it out"}
DATE_FIELD = {"type": "string", "description": "Written as 2026-12-31. Leave out if not given"}
CLAIM_ID_FIELD = {"type": "string", "description": "Such as CLM-1005. Leave out if staff did not write the number"}


def list_tools(connection: sqlite3.Connection) -> list[dict]:
    """Describe the tools for the AI. Names and meanings come from the approved rules and the current SOP."""
    return [
        describe("search_sops", "Find SOP sections about a question.", {
            "query": {"type": "string", "description": "The full question in English, clear without the earlier messages. "
                      "Keep the claim type and what happened. Leave out a part that another tool answers"},
            "topic": {"type": "string", "enum": ["claims work", "something else"],
                      "description": "Claims work includes customers, documents, payments, tickets and time limits"},
            "belief": BELIEF_FIELD,
        }, required=["query", "topic"]),
        describe("get_claim_requirements", "Which documents a claim needs, from the approved rules.", {
            "claim_id": CLAIM_ID_FIELD,
            "claim_types": CLAIM_TYPES_FIELD,
            "amount": {"type": "integer", "description": "Claim amount in rupees. Leave out if not given"},
            "document": {"type": "string", "enum": list_document_names(connection),
                         "description": "Only if staff ask about one document"},
            "wanted": {"type": "string", "enum": ["what is needed", IS_IT_ENOUGH],
                       "description": "What staff want to know. Is it enough: they have a document and ask whether "
                                      "it is all that is needed"},
        }, required=["wanted"]),
        describe("check_reporting_time", "Was one claim reported in time? From the approved rules.", {
            "claim_id": CLAIM_ID_FIELD,
            "claim_types": CLAIM_TYPES_FIELD,
            "wanted": {"type": "string", "enum": ["in time or late", NUMBER_OF_DAYS],
                       "description": "What staff want to know. In time or late: also for \"Is this too late?\" and "
                                      "\"Can they still report it?\", even without dates"},
            "event_date": {**DATE_FIELD, "description": "Accident, theft or discharge date. " + DATE_FIELD["description"]},
            "reported_date": DATE_FIELD,
            "belief": BELIEF_FIELD,
        }, required=["wanted"]),
        describe("get_claim_status", "Look up one claim in our database: its status and its missing documents.", {
            "claim_id": CLAIM_ID_FIELD,
        }),
        describe("propose_ticket", "Prepare a ticket. Staff confirm it later.", {
            "claim_id": CLAIM_ID_FIELD,
            "category": {"type": "string", "enum": [*TICKET_CATEGORIES, NOT_CLEAR], "description":
                         "The one that fits best. Not clear: only if staff did not say what the problem is.\n"
                         + read_sop_table(connection, "When to raise a ticket", "Ticket category: ")},
            "description": {"type": "string", "description": "The problem in one or two sentences, in English. "
                                                             "Use only what staff wrote"},
        }, required=["category"]),
        describe("propose_status_update", "Prepare a status change of one claim. Staff confirm it later.", {
            "claim_id": CLAIM_ID_FIELD,
            "new_status": {"type": "string", "enum": list(ALLOWED_CHANGES), "description": "Leave out if staff did not "
                           "say it.\n" + read_sop_table(connection, "What each status means", "Status: ")},
        }),
    ]


def describe(name: str, description: str, details: dict, required: list[str] | None = None) -> dict:
    """Put one tool in the layout that Gemini expects."""
    parameters = {"type": "object", "properties": details, "required": required or []}
    return {"type": "function", "name": name, "description": description, "parameters": parameters}


def read_sop_table(connection: sqlite3.Connection, title: str, start: str) -> str:
    """The lines of an SOP table, word for word. So if the SOP changes, the AI is told the new meaning too."""
    section = find_section(connection, title)
    return "\n".join(line for line in (section["text"] if section else "").splitlines() if line.startswith(start))


def list_document_names(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute("SELECT required_documents FROM rules ORDER BY rule_id")
    return list(dict.fromkeys(name for row in rows for name in split_list(row["required_documents"])))
