"""Checks that the sample data loads correctly and that bad data is refused.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you add a table, a column or sample rows.
Every test uses its own temporary database, never the real one.
"""
import shutil
import sqlite3
from contextlib import closing

import pytest

from app.config import SAMPLE_DATA_FOLDER
from app.database import TABLES, connect, load_sample_data, prepare_database


@pytest.fixture
def database_file(tmp_path):
    file = tmp_path / "test.db"
    prepare_database(file)
    return file


@pytest.fixture
def connection(database_file):
    with closing(connect(database_file)) as opened:
        yield opened


def count(connection, table):
    return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_sample_data_loads(connection):
    assert count(connection, "claims") == 15
    assert count(connection, "tickets") == 4
    claim = connection.execute("SELECT * FROM claims WHERE claim_id = 'CLM-1004'").fetchone()
    assert claim["amount"] == 500000
    assert claim["status"] == "Under Review"


def test_starting_again_keeps_changes_and_adds_no_duplicates(database_file, connection):
    with connection:
        connection.execute("UPDATE claims SET status = 'Approved' WHERE claim_id = 'CLM-1004'")

    prepare_database(database_file)

    assert count(connection, "claims") == 15
    assert count(connection, "tickets") == 4
    claim = connection.execute("SELECT status FROM claims WHERE claim_id = 'CLM-1004'").fetchone()
    assert claim["status"] == "Approved"


@pytest.mark.parametrize("column, bad_value", [
    ("status", "Finished"),
    ("claim_type", "travel"),
    ("amount", 0),
    ("amount", "5 lakh"),
    ("event_date", "28-12-2026"),
])
def test_bad_claim_values_are_refused(connection, column, bad_value):
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            f"UPDATE claims SET {column} = ? WHERE claim_id = 'CLM-1001'", (bad_value,)
        )


def test_document_for_unknown_claim_is_refused(connection):
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("INSERT INTO claim_documents VALUES ('CLM-9999', 'Claim form')")


def test_one_bad_row_means_nothing_is_loaded(tmp_path):
    folder = tmp_path / "seed"
    shutil.copytree(SAMPLE_DATA_FOLDER, folder)
    with open(folder / "tickets.csv", "a", encoding="utf-8") as file:
        file.write("TKT-999,CLM-9999,Appeal,This claim does not exist,Open,executive_1,2026-12-29\n")

    with closing(connect(tmp_path / "bad.db")) as connection:
        connection.executescript(TABLES)
        with pytest.raises(sqlite3.IntegrityError):
            load_sample_data(connection, folder)
        assert count(connection, "claims") == 0
