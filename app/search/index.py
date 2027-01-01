"""Makes the embedding of each SOP section and keeps it in the database.

Used by: app/search/search.py.
Edit here: to change which text of a section is turned into numbers.

An embedding is made only once for each text. It is saved under a fingerprint (hash) of that text,
so a changed section gets a new one by itself, and the others cost nothing.
"""
import hashlib
import sqlite3

import numpy as np

from app import config
from app.assistant.llm import embed


def get_vectors(connection: sqlite3.Connection, sections: list[dict]) -> np.ndarray:
    """Return one row of numbers for each section, in the same order. Make the missing ones first."""
    texts = [text_to_embed(section) for section in sections]
    saved = {row["text_hash"]: row["vector"] for row in connection.execute("SELECT * FROM sop_vectors")}
    missing = [text for text in texts if fingerprint(text) not in saved]
    if missing:
        new = {
            fingerprint(text): np.array(vector, dtype=np.float32).tobytes()
            for text, vector in zip(missing, embed(missing), strict=True)
        }
        with connection:
            connection.executemany("INSERT OR REPLACE INTO sop_vectors VALUES (?, ?)", new.items())
        saved.update(new)
    return np.array([np.frombuffer(saved[fingerprint(text)], dtype=np.float32) for text in texts])


def text_to_embed(section: dict) -> str:
    """Google's recommended layout for a text that will be searched."""
    return f"title: {section['sop_name']}, {section['section']} | text: {section['text']}"


def fingerprint(text: str) -> str:
    """The same text gives the same fingerprint. The model is included, because models can't be mixed."""
    return hashlib.sha256(f"{config.EMBEDDING_MODEL} {config.EMBEDDING_SIZE} {text}".encode()).hexdigest()
