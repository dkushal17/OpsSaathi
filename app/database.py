"""Creates the database tables and fills the claims tables with the sample data.

Used by: app/ingest/import_sops.py and the tests now, and the app when it starts (from Stage 3).
Edit here: to change a table, add a new entry at the end of MIGRATIONS. If you add a column
to a claims table, also add it to its CSV in data/seed/ and to the INSERT statement below.

To create or update the database by hand: .venv\\Scripts\\python -m app.database
"""
import csv
import sqlite3
from contextlib import closing
from pathlib import Path

from app.config import DATABASE_FILE, SAMPLE_DATA_FOLDER

# Every change to the tables, oldest first. The database remembers how many it already has, so
# each one runs once and saved data is kept.
# Never edit, reorder or remove an entry: databases that already ran it would not notice.
#
# The CHECK rules make the database refuse bad data, even if other code has a mistake.
# "date(x) IS x" is true only for real dates written as 2026-12-31.
MIGRATIONS = [
    # 1. Claims, their documents and tickets
    """
CREATE TABLE IF NOT EXISTS claims (
    claim_id       TEXT PRIMARY KEY,
    policy_number  TEXT NOT NULL,
    customer_name  TEXT NOT NULL,
    phone          TEXT NOT NULL,
    claim_type     TEXT NOT NULL CHECK (claim_type IN
                   ('motor_own_damage', 'motor_theft', 'health_illness', 'health_accident')),
    amount         INTEGER NOT NULL CHECK (typeof(amount) = 'integer' AND amount > 0),
    event_date     TEXT NOT NULL CHECK (date(event_date) IS event_date),
    reported_date  TEXT NOT NULL CHECK (date(reported_date) IS reported_date),
    status         TEXT NOT NULL CHECK (status IN
                   ('Registered', 'Documents Pending', 'Under Review', 'Approved',
                    'Settled', 'Rejected', 'Closed'))
);

CREATE TABLE IF NOT EXISTS claim_documents (
    claim_id  TEXT NOT NULL REFERENCES claims (claim_id),
    document  TEXT NOT NULL,
    PRIMARY KEY (claim_id, document)
);

CREATE TABLE IF NOT EXISTS tickets (
    ticket_id     TEXT PRIMARY KEY,
    claim_id      TEXT REFERENCES claims (claim_id),
    category      TEXT NOT NULL CHECK (category IN
                  ('Document query', 'Late claim review', 'Payment issue', 'Complaint', 'Appeal')),
    description   TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('Open', 'Closed')),
    created_by    TEXT NOT NULL,
    created_date  TEXT NOT NULL CHECK (date(created_date) IS created_date)
);
""",
    # 2. SOP sections
    """
CREATE TABLE IF NOT EXISTS sop_sections (
    document        TEXT NOT NULL,
    section         TEXT NOT NULL,
    text            TEXT NOT NULL CHECK (text != ''),
    effective_date  TEXT NOT NULL CHECK (date(effective_date) IS effective_date),
    status          TEXT NOT NULL CHECK (status IN ('current', 'outdated', 'upcoming')),
    access          TEXT NOT NULL CHECK (access IN ('All staff', 'Managers only')),
    file_name       TEXT NOT NULL,
    PRIMARY KEY (document, section)
);
""",
    # 3. Approved rules. Only app/rules/load_rules.py fills this table.
    """
CREATE TABLE rules (
    rule_id             TEXT PRIMARY KEY,
    claim_types         TEXT NOT NULL,
    comparison          TEXT NOT NULL CHECK (comparison IN ('any', 'above', 'at_least')),
    amount              INTEGER,
    required_documents  TEXT,
    report_within_days  INTEGER,
    source_document     TEXT NOT NULL,
    source_section      TEXT NOT NULL,
    quote               TEXT NOT NULL,
    CHECK ((comparison = 'any') = (amount IS NULL)),
    CHECK ((required_documents IS NULL) != (report_within_days IS NULL))
);
""",
    # 4. Embeddings for meaning search. Only app/search/index.py fills this table.
    """
CREATE TABLE sop_vectors (
    text_hash  TEXT PRIMARY KEY,
    vector     BLOB NOT NULL
);
""",
    # 5. Changes that wait for a person. Only app/actions/confirm.py fills this table. A row stays
    # after it is confirmed, so it also shows who made the change, when, and what it was before.
    # AUTOINCREMENT never uses a number twice, so an old screen can't confirm a newer action.
    """
CREATE TABLE pending_actions (
    action_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL CHECK (kind IN ('ticket', 'status_update', 'manager_question')),
    claim_id     TEXT REFERENCES claims (claim_id),
    old_status   TEXT,
    new_status   TEXT,
    category     TEXT,
    description  TEXT,
    state        TEXT NOT NULL CHECK (state IN ('waiting', 'done', 'cancelled')),
    created_by   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    decided_by   TEXT,
    decided_at   TEXT,
    result       TEXT,
    CHECK ((state = 'waiting') = (decided_by IS NULL))
);
""",
    # 6. Questions that the SOPs could not answer. Only app/actions/confirm.py fills this table.
    """
CREATE TABLE manager_questions (
    question_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    question     TEXT NOT NULL CHECK (question != ''),
    asked_by     TEXT NOT NULL,
    asked_date   TEXT NOT NULL CHECK (date(asked_date) IS asked_date)
);
""",
    # 7. Who changed what, for managers. Only app/actions/confirm.py fills it. The triggers refuse
    # every later change, so an entry can't be corrected or removed by mistake.
    """
CREATE TABLE audit_log (
    log_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    staff_name   TEXT NOT NULL,
    role         TEXT NOT NULL,
    what         TEXT NOT NULL,
    claim_id     TEXT,
    before       TEXT,
    after        TEXT,
    outcome      TEXT NOT NULL CHECK (outcome IN ('done', 'refused')),
    reason       TEXT
);
CREATE TRIGGER audit_log_keep BEFORE UPDATE ON audit_log BEGIN SELECT RAISE(ABORT, 'The log is never changed'); END;
CREATE TRIGGER audit_log_stay BEFORE DELETE ON audit_log BEGIN SELECT RAISE(ABORT, 'The log is never deleted'); END;
""",
    # 8. The emergency switch: one row, which says whether changes are possible at all.
    """
CREATE TABLE action_switch (is_on INTEGER NOT NULL CHECK (is_on IN (0, 1)));
INSERT INTO action_switch VALUES (1);
""",
]


def connect(database_file: Path = DATABASE_FILE) -> sqlite3.Connection:
    """Open the database. Rows can be read by column name, such as row["status"]."""
    connection = sqlite3.connect(database_file)
    connection.row_factory = sqlite3.Row
    # SQLite ignores links between tables unless this is switched on for each connection.
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def update_tables(connection: sqlite3.Connection) -> None:
    """Run the migrations this database doesn't have yet. If one fails, that one is undone."""
    # user_version is a number SQLite keeps inside the database file. A new file has 0.
    done = connection.execute("PRAGMA user_version").fetchone()[0]
    # Rebuilding a table means dropping the old one, which the links would otherwise block.
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        for number, sql in enumerate(MIGRATIONS[done:], start=done + 1):
            connection.executescript(f"BEGIN; {sql} PRAGMA user_version = {number}; COMMIT;")
    except sqlite3.Error:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON")


def read_csv(file: Path) -> list[dict]:
    """Read a CSV file as a list of rows. Empty cells become None."""
    # utf-8-sig also accepts the hidden mark Excel adds when it saves a CSV.
    with open(file, encoding="utf-8-sig", newline="") as opened_file:
        return [
            {column: value or None for column, value in row.items()}
            for row in csv.DictReader(opened_file)
        ]


def load_sample_data(connection: sqlite3.Connection, folder: Path = SAMPLE_DATA_FOLDER) -> None:
    """Copy the three CSV files into the tables. If any row is bad, nothing is saved."""
    with connection:
        connection.executemany(
            """INSERT INTO claims VALUES (:claim_id, :policy_number, :customer_name, :phone,
               :claim_type, :amount, :event_date, :reported_date, :status)""",
            read_csv(folder / "claims.csv"),
        )
        connection.executemany(
            "INSERT INTO claim_documents VALUES (:claim_id, :document)",
            read_csv(folder / "claim_documents.csv"),
        )
        connection.executemany(
            """INSERT INTO tickets VALUES (:ticket_id, :claim_id, :category, :description,
               :status, :created_by, :created_date)""",
            read_csv(folder / "tickets.csv"),
        )


def reset_sample_data(connection: sqlite3.Connection) -> None:
    """Bring back the claims and tickets of the start. SOPs, rules and embeddings stay. All or nothing."""
    for table in ("pending_actions", "manager_questions", "tickets", "claim_documents", "claims"):
        connection.execute(f"DELETE FROM {table}")
    load_sample_data(connection)  # saves the deleting and the loading together


def prepare_database(database_file: Path = DATABASE_FILE) -> None:
    """Create or update the tables, and load the sample data only if there are no claims yet."""
    with closing(connect(database_file)) as connection:
        update_tables(connection)
        claim_count = connection.execute("SELECT COUNT(*) FROM claims").fetchone()[0]
        if claim_count == 0:
            load_sample_data(connection)


if __name__ == "__main__":
    prepare_database()
    with closing(connect()) as connection:
        for table in ("claims", "claim_documents", "tickets"):
            count = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"{table}: {count} rows")
