"""Checks a ticket or status change that staff ask for, and writes the preview. It saves nothing.

Used by: app/assistant/run_tools.py, tools.py and answer.py; app/terminal.py; app/actions/confirm.py.
Edit here: what is checked before staff can confirm, the ticket categories, or the text of a preview.
Which status can follow which is in status_rules.py. Everything that saves is in confirm.py.
"""
import sqlite3
from dataclasses import dataclass, field

from app.actions.find_claim import (ASK_CLAIM_NUMBER, describe_documents, find_claim, find_missing_documents,
                                    find_section, find_status_meaning, no_such_claim)
from app.actions.status_rules import ALLOWED_CHANGES, NEED_ALL_DOCUMENTS, is_allowed, is_final
from app.rules.apply_rules import rupees

# The categories of STS-01, section 5, each with the claim status it is meant for. None means any status.
TICKET_CATEGORIES = {
    "Document query": None,
    "Late claim review": None,
    "Payment issue": "Approved",
    "Complaint": None,
    "Appeal": "Rejected",
}
LONGEST_DESCRIPTION = 300  # letters. STS-01 asks for one or two sentences

# Word for word from STS-01, sections 3 and 4. A test fails if the SOP no longer says this.
MANAGERS_ONLY = "Only a claims manager can change the status of a claim."
CLOSE_AFTER = "After 30 days without the documents: the claim can be moved to Closed."


@dataclass
class Proposal:
    """One change that a person can confirm. kind is "ticket", "status_update" or "manager_question"."""
    kind: str
    claim_id: str | None = None
    old_status: str | None = None
    new_status: str | None = None
    category: str | None = None
    description: str | None = None


@dataclass
class ActionAnswer:
    """kind is "propose" (staff can confirm it), "blocked" (not allowed) or "ask" (details are missing)."""
    kind: str
    text: str
    sources: list[dict] = field(default_factory=list)  # each has a document and section
    proposal: Proposal | None = None


def propose_status_update(connection: sqlite3.Connection, claim_id: str | None, new_status: str | None) -> ActionAnswer:
    """Prepare a status change, or say why it is not allowed."""
    if not claim_id:
        return ActionAnswer("ask", ASK_CLAIM_NUMBER)
    claim = find_claim(connection, claim_id)
    if claim is None:
        return ActionAnswer("blocked", no_such_claim(claim_id))
    if new_status not in list(ALLOWED_CHANGES):  # missing, or not one of the seven statuses
        return ActionAnswer("ask", f"Which status should {claim_id} move to? It is {claim['status']} now.")
    obstacle, sources = find_obstacle(connection, claim, new_status)
    if obstacle:
        return ActionAnswer("blocked", obstacle, sources)
    text = f"Ready to confirm: move {claim_id} from {claim['status']} to {new_status}. Nothing is saved yet."
    proposal = Proposal("status_update", claim_id, old_status=claim["status"], new_status=new_status)
    return ActionAnswer("propose", text, sources, proposal)


def find_obstacle(connection: sqlite3.Connection, claim: dict, new_status: str) -> tuple[str, list[dict]]:
    """Why this change is not allowed, and the SOP sections that say so. The text is empty if it is allowed.

    It runs twice: before the preview, and again on Confirm.
    """
    claim_id, old_status = claim["claim_id"], claim["status"]
    sources = find_source(connection, "Allowed status changes")
    if new_status == old_status:
        return f"{claim_id} is already {old_status}.", sources
    if is_final(old_status):
        return f"{claim_id} can't move to {new_status}. It is {old_status}, and this status is final.", sources
    if not is_allowed(old_status, new_status):
        return (f"{claim_id} can't move to {new_status}. It is {old_status}, and can move only to: "
                f"{', '.join(ALLOWED_CHANGES[old_status])}."), sources
    if new_status in NEED_ALL_DOCUMENTS:
        check = find_missing_documents(connection, claim)
        if check.problem:  # not checked is not the same as complete
            return f"{claim_id} can't move to {new_status}, because its documents can't be checked. {check.problem}", sources
        if check.missing:
            meaning, where = find_status_meaning(connection, "Under Review")
            reason = f" The SOP says about Under Review: {meaning}" if meaning else ""
            return (f"{claim_id} can't move to {new_status} yet. Missing: {', '.join(check.missing)}.{reason}",
                    [*where, *check.sources])
    return "", sources


def propose_ticket(connection: sqlite3.Connection, claim_id: str | None, category: str | None,
                   description: str | None) -> ActionAnswer:
    """Prepare a ticket. It may have no claim number, such as a complaint from someone who has no claim yet."""
    if claim_id and find_claim(connection, claim_id) is None:
        return ActionAnswer("blocked", no_such_claim(claim_id))
    sources = find_source(connection, "When to raise a ticket")
    if category not in list(TICKET_CATEGORIES):
        return ActionAnswer("ask", "Please tell me what the problem is, and the ticket category if you know it: "
                                   f"{', '.join(TICKET_CATEGORIES)}.", sources)
    description = " ".join(str(description or "").split())
    if not description or len(description) > LONGEST_DESCRIPTION:
        return ActionAnswer("ask", "Please describe the problem in one or two sentences.", sources)
    about = f"for {claim_id}" if claim_id else "without a claim number"
    text = f"Ready to confirm: a ticket {about}, category {category}. It says: \"{description}\" Nothing is saved yet."
    return ActionAnswer("propose", text, sources, Proposal("ticket", claim_id, category=category, description=description))


def propose_question(question: str) -> Proposal:
    """For a question that the SOPs could not answer, so that the claims manager can."""
    return Proposal("manager_question", description=" ".join(question.split()))


def write_preview(connection: sqlite3.Connection, proposal: Proposal) -> str:
    """What a person reads before confirming. Only here is the customer's name shown: it never goes to the AI."""
    if proposal.kind == "manager_question":
        return f"Question for the claims manager\n{proposal.description}"
    claim = find_claim(connection, proposal.claim_id) if proposal.claim_id else None
    about = "none"
    if claim:
        about = (f"{claim['claim_id']}, {claim['customer_name']}, {claim['claim_type'].replace('_', ' ')}, "
                 f"{rupees(claim['amount'])}, {claim['status']}")
    if proposal.kind == "ticket":
        lines = ["New ticket", f"Claim: {about}", f"Category: {proposal.category}", f"Description: {proposal.description}",
                 *list_ticket_notes(connection, proposal, claim)]
    else:
        lines = ["Status change", f"Claim: {about}", f"New status: {proposal.new_status}",
                 *list_status_notes(connection, proposal, claim)]
    return "\n".join(lines)


def list_ticket_notes(connection: sqlite3.Connection, proposal: Proposal, claim: dict | None) -> list[str]:
    """Things that look wrong. Code only warns, because the SOP doesn't forbid them. The person decides."""
    if claim is None:
        return ["Note: no claim number was given. STS-01 asks for it if there is one."]
    notes = []
    meant_for = TICKET_CATEGORIES[proposal.category]
    if meant_for and claim["status"] != meant_for:
        notes.append(f"Note: {proposal.category} is for a claim that is {meant_for}. This one is {claim['status']}.")
    open_tickets = connection.execute(
        "SELECT ticket_id FROM tickets WHERE claim_id = ? AND category = ? AND status = 'Open'",
        (claim["claim_id"], proposal.category))
    for ticket in open_tickets:
        notes.append(f"Note: the claim already has an open ticket in this category: {ticket['ticket_id']}.")
    return notes


def list_status_notes(connection: sqlite3.Connection, proposal: Proposal, claim: dict) -> list[str]:
    """What the person must know or check, because code can't check it yet."""
    notes = [describe_documents(find_missing_documents(connection, claim)), f"Note: {MANAGERS_ONLY}"]
    if proposal.new_status == "Closed":
        notes.append(f"Note: {CLOSE_AFTER} The app doesn't know when the 30 days started. Please check.")
    return notes


def find_source(connection: sqlite3.Connection, title: str) -> list[dict]:
    """The current SOP section with this title, in the form that answers use."""
    section = find_section(connection, title)
    return [{"document": section["document"], "section": section["section"]}] if section else []
