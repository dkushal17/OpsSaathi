"""Checks that SOP files are read completely and correctly.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you add an SOP file, or change how files are read.
"""
import re
from collections import Counter
from contextlib import closing
from datetime import date

import pytest

from app.config import PROJECT_FOLDER
from app.database import connect, prepare_database, read_csv
from app.ingest.import_sops import import_sops
from app.ingest.read_files import Block, clean_rows, read_file
from app.ingest.split import read_replaced_document, split_sections

SOPS = PROJECT_FOLDER / "data" / "sops"
PDF_SOURCE = PROJECT_FOLDER / "data" / "pdf_source"
PDF_NAMES = [file.stem for file in SOPS.glob("*.pdf")]


def headings(blocks):
    return [block.content for block in blocks if block.kind == "heading"]


def tables(blocks):
    return [block.content for block in blocks if block.kind == "table"]


def words_only(blocks):
    """All words in order, without list markers, which Word and PDF store differently."""
    parts = []
    for block in blocks:
        if block.kind == "table":
            parts += [cell for row in block.content for cell in row]
        else:
            is_list_item = block.kind == "text"
            parts.append(re.sub(r"^(-|\d+\.) ", "", block.content) if is_list_item else block.content)
    return " ".join(" ".join(parts).split())


def test_numbered_list_in_pdf_is_not_mistaken_for_headings():
    blocks = read_file(SOPS / "REG-01_v1.0_Claim_Registration.pdf")
    assert headings(blocks) == [
        "1. Purpose", "2. Details to collect", "3. Check for a duplicate",
        "4. Register and acknowledge", "5. Claims reported late",
    ]


@pytest.mark.parametrize("file_name, limit", [
    ("MOT-01_v1.0_Motor_Claims.docx", "Above ₹3,00,000"),
    ("MOT-01_v2.0_Motor_Claims.pdf", "Above ₹5,00,000"),
])
def test_word_and_pdf_tables_are_read_the_same_way(file_name, limit):
    details, documents = tables(read_file(SOPS / file_name))
    assert details[0] == ["Document ID", "MOT-01"]
    assert documents == [
        ["Claim amount", "Documents needed"],
        ["Any amount", "Claim form, RC copy, driving licence copy, repair estimate"],
        ["₹50,000 and above", "All of the above, and a surveyor report"],
        [limit, "All of the above, and a second surveyor report"],
    ]


def test_excel_sheets_become_sections():
    blocks = read_file(SOPS / "SVC-01_v1.0_Service_Times.xlsx")
    assert headings(blocks) == ["1. Service times", "2. Ticket teams", "3. Late claim exceptions"]
    assert ["Pay an approved claim", "5 working days", "Claim approved"] in tables(blocks)[1]


@pytest.mark.parametrize("name", PDF_NAMES)
def test_pdf_has_the_same_text_as_its_word_original(name):
    """Fails if someone edits the Word file but forgets to save the PDF again."""
    assert words_only(read_file(SOPS / f"{name}.pdf")) == words_only(read_file(PDF_SOURCE / f"{name}.docx"))


@pytest.mark.parametrize("file", [f for f in SOPS.iterdir() if f.suffix in (".pdf", ".docx", ".xlsx")], ids=lambda f: f.name)
def test_page_footer_is_left_out(file):
    assert "not real regulations" not in words_only(read_file(file))


def test_uneven_pdf_table_is_refused():
    with pytest.raises(ValueError, match="different lengths"):
        clean_rows([["Claim amount", "Documents needed"], ["Any amount", None]])


def test_unknown_file_type_is_refused(tmp_path):
    with pytest.raises(ValueError, match="Cannot read"):
        read_file(tmp_path / "sop.txt")


# From here on: splitting into sections, versions and saving.

@pytest.fixture
def connection(tmp_path):
    prepare_database(tmp_path / "test.db")
    with closing(connect(tmp_path / "test.db")) as opened:
        yield opened


def statuses(connection):
    return dict(connection.execute("SELECT DISTINCT document, status FROM sop_sections").fetchall())


def test_every_section_is_saved_once_and_traces_to_its_file(connection):
    import_sops(connection)
    import_sops(connection)  # a second import must replace the sections, not add them again
    rows = connection.execute("SELECT * FROM sop_sections").fetchall()
    assert Counter(row["document"] for row in rows) == {
        "REG-01 v1.0": 5, "MOT-01 v1.0": 5, "MOT-01 v2.0": 5,
        "HLT-01 v1.0": 5, "STS-01 v1.0": 5, "SVC-01 v1.0": 3,
    }
    for row in rows:
        assert (SOPS / row["file_name"]).exists()
        assert row["file_name"].startswith(row["document"].replace(" ", "_"))


def test_table_rows_keep_their_column_names(connection):
    import_sops(connection)
    text = connection.execute(
        "SELECT text FROM sop_sections WHERE document = 'MOT-01 v2.0' AND section LIKE '3.%'"
    ).fetchone()["text"]
    assert ("Claim amount: Above ₹5,00,000 | "
            "Documents needed: All of the above, and a second surveyor report") in text


def test_old_version_is_outdated_only_after_the_new_one_starts(connection):
    import_sops(connection, today=date(2026, 6, 30))
    assert statuses(connection)["MOT-01 v1.0"] == "current"
    assert statuses(connection)["MOT-01 v2.0"] == "upcoming"

    import_sops(connection, today=date(2026, 7, 1))
    assert statuses(connection)["MOT-01 v1.0"] == "outdated"
    assert statuses(connection)["MOT-01 v2.0"] == "current"
    assert statuses(connection)["HLT-01 v1.0"] == "current"


def test_only_the_exceptions_sheet_is_for_managers(connection):
    import_sops(connection)
    rows = connection.execute("SELECT section FROM sop_sections WHERE access = 'Managers only'").fetchall()
    assert [row["section"] for row in rows] == ["3. Late claim exceptions"]


def test_every_source_in_the_test_questions_is_a_current_section(connection):
    import_sops(connection)
    rows = connection.execute("SELECT document, section FROM sop_sections WHERE status = 'current'")
    current = {tuple(row) for row in rows}
    for question in read_csv(PROJECT_FOLDER / "tests" / "expected" / "questions.csv"):
        if question["document"]:
            for section in question["section"].split(" | "):
                assert (question["document"], section) in current, question["id"]


def test_sop_without_details_or_headings_is_refused():
    with pytest.raises(ValueError, match="Document ID"):
        split_sections([Block("heading", "1. Purpose"), Block("text", "Some text")], "new.docx")
    with pytest.raises(ValueError, match="No numbered headings"):
        split_sections([Block("text", "Some text")], "new.docx")


def test_unclear_replaces_line_is_refused():
    assert read_replaced_document("MOT-01 version 1.0 (1 April 2024)") == "MOT-01 v1.0"
    with pytest.raises(ValueError, match="Cannot understand"):
        read_replaced_document("the old motor SOP")
