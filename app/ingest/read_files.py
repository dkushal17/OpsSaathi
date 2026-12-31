"""Reads a PDF, Word or Excel SOP into one simple list of blocks, in reading order.

Used by: app/ingest/import_sops.py.
Edit here: to support another file type, or if headings or tables are read wrongly.

Whatever the file type, the result looks the same:
    Block("heading", "2. Time to report a claim")
    Block("text", "The customer must report an accident or theft within 3 days. ...")
    Block("table", [["Claim amount", "Documents needed"], ["Any amount", "Claim form, ..."]])
"""
import re
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import openpyxl
import pdfplumber
from docx import Document
from docx.table import Table


class Block(NamedTuple):
    kind: str  # "heading", "text" or "table"
    content: str | list[list[str]]  # rows of cells for a table, otherwise plain text


def read_file(file: Path) -> list[Block]:
    """Choose the right reader from the file's ending."""
    readers = {".docx": read_word, ".pdf": read_pdf, ".xlsx": read_excel}
    if file.suffix.lower() not in readers:
        raise ValueError(f"Cannot read {file.name}. Use a .pdf, .docx or .xlsx file.")
    return readers[file.suffix.lower()](file)


def read_word(file: Path) -> list[Block]:
    """Word marks headings with a style, so nothing has to be guessed."""
    blocks = []
    for item in Document(file).iter_inner_content():
        if isinstance(item, Table):
            rows = [[cell.text.strip() for cell in row.cells] for row in item.rows]
            blocks.append(Block("table", rows))
        elif item.text.strip():
            text = item.text.strip()
            if item.style.name == "Heading 1":
                blocks.append(Block("heading", text))
            elif item.style.name.startswith("List"):
                blocks.append(Block("text", f"- {text}"))
            else:
                blocks.append(Block("text", text))
    return blocks


def read_pdf(file: Path) -> list[Block]:
    """A PDF has no heading style, so text size decides what is a heading or a footer."""
    blocks = []
    with pdfplumber.open(file) as pdf:
        sizes = Counter(round(char["size"]) for page in pdf.pages for char in page.chars)
        body_size = sizes.most_common(1)[0][0]
        for page in pdf.pages:
            blocks.extend(read_pdf_page(page, body_size))
    return blocks


def read_pdf_page(page, body_size: int) -> list[Block]:
    """Read one page. Lines inside a table are skipped, because the table already has them."""
    tables = page.find_tables()
    found = [(table.bbox[1], Block("table", clean_rows(table.extract()))) for table in tables]
    previous_top = None
    for line in page.extract_text_lines(return_chars=True):
        top, text = line["top"], line["text"].strip()
        size = round(line["chars"][0]["size"])
        inside_table = any(table.bbox[1] <= top <= table.bbox[3] for table in tables)
        if inside_table or size < body_size:  # smaller than normal text: the page footer
            continue
        if size > body_size:
            # The number tells a section heading from the document title. The size tells it
            # from a numbered list, which also starts with "1.".
            kind = "heading" if re.match(r"\d+\. ", text) else "text"
            found.append((top, Block(kind, text)))
            previous_top = None
            continue
        starts_item = text.startswith("•") or re.match(r"\d+\. ", text)
        is_next_line = previous_top is not None and top - previous_top < 2 * body_size
        if is_next_line and not starts_item:  # the same paragraph, wrapped onto a new line
            start, block = found.pop()
            found.append((start, Block("text", f"{block.content} {text}")))
        else:
            found.append((top, Block("text", text.replace("•", "-", 1))))
        previous_top = top
    # Tables were found first, so sort by position on the page to restore the reading order.
    return [block for _, block in sorted(found, key=lambda item: item[0])]


def clean_rows(rows: list[list[str | None]]) -> list[list[str]]:
    """Remove the empty extra cells that shaded table borders create in a PDF."""
    cleaned = [[" ".join(cell.split()) for cell in row if cell] for row in rows]
    if len({len(row) for row in cleaned}) != 1:
        # A really empty cell would move the others sideways, so stop instead of guessing.
        raise ValueError(f"A PDF table has rows of different lengths: {cleaned}")
    return cleaned


def read_excel(file: Path) -> list[Block]:
    """Each sheet is one section. Cell A1 is its heading, and a blank row ends a table."""
    blocks = []
    for sheet in openpyxl.load_workbook(file):
        blocks.append(Block("heading", str(sheet["A1"].value)))
        table = []
        for row in sheet.iter_rows(min_row=2):
            cells = [str(cell.value).strip() for cell in row if cell.value is not None]
            if len(cells) > 1:
                table.append(cells)
                continue
            if table:
                blocks.append(Block("table", table))
                table = []
            is_footer = row[0].font.sz < 11  # the same small print as a page footer
            if cells and not is_footer:
                blocks.append(Block("text", cells[0]))
        if table:
            blocks.append(Block("table", table))
    return blocks
