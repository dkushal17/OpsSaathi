"""Checks that SOP files are read completely and correctly.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you add an SOP file, or change how files are read.
"""
import re

import pytest

from app.config import PROJECT_FOLDER
from app.ingest.read_files import clean_rows, read_file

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
