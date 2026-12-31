"""Turns the blocks of one SOP into sections, each knowing its document, version and date.

Used by: app/ingest/import_sops.py.
Edit here: to add a field to every section, or to change how a table is written as text.
"""
import re
from datetime import datetime

from app.ingest.read_files import Block


def split_sections(blocks: list[Block], file_name: str) -> list[dict]:
    """Start a new section at every heading. Text before the first heading is only the title."""
    details = {}
    sections = []
    for block in blocks:
        if is_details_table(block):
            details = dict(block.content)
            # In Excel the details come after the sheet's heading, and each sheet has its own.
            if sections:
                sections[-1]["details"] = details
        elif block.kind == "heading":
            sections.append({"title": block.content, "details": details, "parts": []})
        elif sections:
            is_table = block.kind == "table"
            sections[-1]["parts"].append(table_to_text(block.content) if is_table else block.content)
    if not sections:
        raise ValueError(f"No numbered headings were found in {file_name}.")
    return [build_section(section, file_name) for section in sections]


def is_details_table(block: Block) -> bool:
    """The details table (document ID, version, dates) is at the top of every SOP."""
    return block.kind == "table" and block.content[0][0] == "Document ID"


def table_to_text(rows: list[list[str]]) -> str:
    """Repeat the column names on every row, so a limit is never separated from its meaning."""
    names, *data = rows
    return "\n".join(
        " | ".join(f"{name}: {cell}" for name, cell in zip(names, row, strict=True)) for row in data
    )


def build_section(section: dict, file_name: str) -> dict:
    """Combine a section with the details of its SOP, ready to save in the database."""
    details = section["details"]
    try:
        return {
            "document": f"{details['Document ID']} v{details['Version']}",
            "section": section["title"],
            "text": "\n".join(section["parts"]),
            "effective_date": read_date(details["Effective date"]),
            "access": details["Access"],
            "file_name": file_name,
            "replaces": read_replaced_document(details["Replaces"]),
        }
    except KeyError as missing:
        raise ValueError(f"{file_name} has no {missing} in its details table.") from missing


def read_date(text: str) -> str:
    """Change "1 July 2026" to "2026-07-01", so dates sort and compare correctly."""
    return datetime.strptime(text, "%d %B %Y").date().isoformat()


def read_replaced_document(text: str) -> str | None:
    """Change "MOT-01 version 1.0 (1 April 2024)" to "MOT-01 v1.0". "None" means no document."""
    if text == "None":
        return None
    match = re.match(r"(\S+) version (\S+)", text)
    if not match:
        # Ignoring this could leave an old SOP marked as current.
        raise ValueError(f"Cannot understand which SOP is replaced: {text}")
    return f"{match[1]} v{match[2]}"
