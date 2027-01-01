"""Finds the SOP sections that best match a question, by meaning and by keyword.

Used by: app/assistant/answer.py and tests/practice_search.py.
Edit here: how the two kinds of search are joined, which sections may be searched, or the filler words.
The number of results, the relevance limit and the weight of meaning search are in app/config.py.

Try it: .venv\\Scripts\\python -m app.search.search "My car was stolen. What now?"
"""
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import numpy as np
from rank_bm25 import BM25Okapi

from app import config
from app.assistant.llm import AIError, embed
from app.database import connect
from app.search.index import get_vectors

# Words that say nothing about the topic. Without this list, "What now?" matches the section
# "What each status means".
FILLER_WORDS = set("""
    a an and are as at be been but by can could did do does for from had has have how i if in is it its
    me my now of on or our please should so that the their them then there they this to us was we were
    what when where which who why will with would you your
""".split())


def search(connection: sqlite3.Connection, question: str) -> list[dict]:
    """Return the best sections, best first, or an empty list if nothing is similar enough."""
    results = rank_sections(connection, question)
    if max(result["similarity"] for result in results) < config.RELEVANCE_LIMIT:
        return []
    return results[:config.SEARCH_RESULTS]


def rank_sections(connection: sqlite3.Connection, question: str) -> list[dict]:
    """Put every searchable section in order, using both kinds of search."""
    sections = find_searchable(connection)
    if not sections:
        raise ValueError("No SOP sections are saved. Run: python -m app.ingest.import_sops")
    similarities = compare_meaning(connection, sections, question)
    keyword_scores = compare_keywords(sections, question)
    points = add_points(similarities, keyword_scores)
    results = [
        {**section, "similarity": float(similarity), "keyword_score": float(score)}
        for section, similarity, score in zip(sections, similarities, keyword_scores, strict=True)
    ]
    return [results[i] for i in np.argsort(-points, kind="stable")]


def find_searchable(connection: sqlite3.Connection) -> list[dict]:
    """Only current sections, so an old SOP can never be the answer.

    Sections for managers are left out until the app knows the user's role (Stage 6).
    """
    rows = connection.execute(
        """SELECT document, section, text, file_name FROM sop_sections
           WHERE status = 'current' AND access = 'All staff' ORDER BY document, section"""
    )
    return [{**row, "sop_name": read_sop_name(row["file_name"])} for row in rows]


def read_sop_name(file_name: str) -> str:
    """Change "MOT-01_v2.0_Motor_Claims.pdf" to "Motor Claims".

    A section such as "1. Purpose" doesn't say which SOP it is from, so the name is searched too.
    """
    name = Path(file_name).stem
    match = re.fullmatch(r"[^_]+_v[\d.]+_(.+)", name)
    return (match[1] if match else name).replace("_", " ")


def compare_meaning(connection: sqlite3.Connection, sections: list[dict], question: str) -> np.ndarray:
    """Similarity from about 0 (unrelated) to 1 (same meaning). Finds "theft" for "stolen"."""
    question_vector = np.array(embed([f"task: question answering | query: {question}"])[0])
    vectors = get_vectors(connection, sections)
    lengths = np.linalg.norm(vectors, axis=1) * np.linalg.norm(question_vector)
    return vectors @ question_vector / lengths


def compare_keywords(sections: list[dict], question: str) -> np.ndarray:
    """BM25: a section scores more when it has the question's words, rare words most."""
    words = [split_words(f"{section['sop_name']} {section['section']} {section['text']}") for section in sections]
    return BM25Okapi(words).get_scores(split_words(question))


def split_words(text: str) -> list[str]:
    """Lower-case words without filler words and endings. An amount such as 5,00,000 stays in one piece."""
    words = re.findall(r"\d[\d,]*\d|\w+", text.lower())
    return [remove_ending(word) for word in words if word not in FILLER_WORDS]


def remove_ending(word: str) -> str:
    """Make "damage" and "damaged" the same word. The result needn't be a real word."""
    if len(word) <= 4 or not word.isalpha():
        return word
    return re.sub(r"(ing|ed|es|s|e)$", "", word)


def add_points(similarities: np.ndarray, keyword_scores: np.ndarray) -> np.ndarray:
    """Join the two searches by position, because their scores can't be compared directly.

    A section gets 1/61 for first place, 1/62 for second, and so on, from each search.
    This is "reciprocal rank fusion", and 60 is its usual constant. Meaning search counts more,
    because staff often use other words than the SOP.
    """
    points = np.zeros(len(similarities))
    for scores, weight in ((similarities, config.MEANING_WEIGHT), (keyword_scores, 1)):
        for place, i in enumerate(np.argsort(-scores, kind="stable"), start=1):
            if scores[i] > 0:  # no shared word means no keyword points
                points[i] += weight / (60 + place)
    return points


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    with closing(connect()) as opened:
        try:
            for result in search(opened, " ".join(sys.argv[1:])) or ["Nothing similar was found"]:
                print(result if isinstance(result, str) else
                      f"{result['similarity']:.3f} | {result['document']} | {result['section']}")
        except (AIError, ValueError) as error:
            print(f"Not working: {error}")
