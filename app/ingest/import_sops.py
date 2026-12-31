"""Reads every SOP in data/sops/, marks old versions as outdated and saves all sections.

Used by: you, after changing an SOP. The app will also call it at startup (Stage 3).
Edit here: how current and outdated SOPs are decided, or what is saved.

Run with: .venv\\Scripts\\python -m app.ingest.import_sops
"""
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

from app.config import SOP_FOLDER
from app.database import connect, prepare_database
from app.ingest.read_files import read_file
from app.ingest.split import split_sections


def read_all_sops(folder: Path = SOP_FOLDER) -> list[dict]:
    """Read and split every SOP. Files that start with "." or "~" are editors' temporary files."""
    files = sorted(file for file in folder.iterdir() if not file.name.startswith((".", "~")))
    return [section for file in files for section in split_sections(read_file(file), file.name)]


def mark_status(sections: list[dict], today: date) -> None:
    """An SOP is outdated only when another SOP says it replaces it and has already started."""
    started = [s for s in sections if s["effective_date"] <= today.isoformat()]
    replaced = {s["replaces"] for s in started}
    for section in sections:
        if section["document"] in replaced:
            section["status"] = "outdated"
        elif section in started:
            section["status"] = "current"
        else:
            section["status"] = "upcoming"


def save_sections(connection: sqlite3.Connection, sections: list[dict]) -> None:
    """Replace all saved sections. If one fails, the old ones are kept."""
    with connection:
        connection.execute("DELETE FROM sop_sections")
        connection.executemany(
            """INSERT INTO sop_sections VALUES
               (:document, :section, :text, :effective_date, :status, :access, :file_name)""",
            sections,
        )


def import_sops(connection: sqlite3.Connection, today: date | None = None) -> list[dict]:
    """Do the whole import and return the sections. Tests can pass a different "today"."""
    sections = read_all_sops()
    mark_status(sections, today or date.today())
    save_sections(connection, sections)
    return sections


if __name__ == "__main__":
    prepare_database()
    with closing(connect()) as connection:
        imported = import_sops(connection)
    for item in imported:
        print(f"{item['document']} | {item['status']:8} | {item['access']:13} | {item['section']} | {item['file_name']}")
    print(f"{len(imported)} sections saved")
