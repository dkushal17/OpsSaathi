"""Checks how sections are found, with pretend embeddings. Needs no key and no internet.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you change how the two searches are joined, or which sections may be searched.
These tests don't show how well real search works. tests/practice_search.py does that.
"""
import re
from collections import Counter
from contextlib import closing
from datetime import date

import numpy as np
import pytest

from app import config
from app.config import PROJECT_FOLDER
from app.database import connect, prepare_database, read_csv
from app.ingest.import_sops import import_sops
from app.search import index, search

# A pretend embedding has one number for each topic: how often its words are in the text.
TOPICS = [("theft", "stolen", "keys"), ("bill", "bills", "photocopy"), ("late", "days"), ("status", "approved")]


def pretend_embed(texts):
    words = [re.findall(r"\w+", text.lower()) for text in texts]
    return [[sum(w.count(word) for word in topic) for topic in TOPICS] + [0.01] for w in words]


@pytest.fixture(scope="module")
def database_file(tmp_path_factory):
    file = tmp_path_factory.mktemp("search") / "test.db"
    prepare_database(file)
    with closing(connect(file)) as connection:
        import_sops(connection, today=date(2026, 12, 31))
    return file


@pytest.fixture
def embedded(monkeypatch):
    """Use the pretend embeddings, and remember every text that was sent."""
    sent = []

    def embed(texts):
        sent.extend(texts)
        return pretend_embed(texts)
    monkeypatch.setattr(index, "embed", embed)
    monkeypatch.setattr(search, "embed", embed)
    return sent


@pytest.fixture
def connection(database_file, embedded):
    with closing(connect(database_file)) as opened:
        yield opened


def test_meaning_finds_a_section_that_shares_no_words(connection):
    assert not any("stolen" in section["text"].lower() for section in search.find_searchable(connection))
    assert "theft" in search.search(connection, "stolen")[0]["text"].lower()


def test_keywords_find_an_exact_name(connection):
    # "Finance" is in no topic, so only keyword search can find it.
    best = search.rank_sections(connection, "Finance")[0]
    assert (best["document"], best["section"]) == ("SVC-01 v1.0", "2. Ticket teams")


def test_old_and_managers_only_sections_are_never_searched(connection):
    found = search.rank_sections(connection, "latest day a manager can accept a late theft claim, 7 days")
    places = {(result["document"], result["section"]) for result in found}
    assert len(places) == 22
    assert "MOT-01 v1.0" not in {document for document, _ in places}
    assert ("SVC-01 v1.0", "3. Late claim exceptions") not in places


def test_nothing_is_returned_below_the_relevance_limit(connection, monkeypatch):
    monkeypatch.setattr(search, "compare_meaning", lambda _, sections, __: np.full(len(sections), 0.59))
    monkeypatch.setattr(config, "RELEVANCE_LIMIT", 0.60)
    assert search.search(connection, "theft") == []
    monkeypatch.setattr(config, "RELEVANCE_LIMIT", 0.59)
    assert len(search.search(connection, "theft")) == config.SEARCH_RESULTS


def test_a_section_found_by_both_searches_wins():
    meaning, keywords = np.array([0.9, 0.8, 0.1]), np.array([0.0, 5.0, 0.0])
    assert np.argmax(search.add_points(meaning, keywords)) == 1  # the first section has no matching word


def test_meaning_counts_more_than_keywords():
    meaning, keywords = np.array([0.8, 0.9]), np.array([2.0, 1.0])  # each search puts another section first
    assert np.argmax(search.add_points(meaning, keywords)) == 1


def test_the_only_section_with_the_exact_word_wins_from_any_place():
    """This is why MEANING_WEIGHT isn't higher than 3: with 4, the last of 22 sections would lose."""
    meaning, keywords = np.linspace(0.8, 0.6, 22), np.zeros(22)
    keywords[-1] = 5.0  # such as "Finance", which meaning search doesn't understand well
    assert np.argmax(search.add_points(meaning, keywords)) == 21


def test_each_section_has_the_name_of_its_sop(connection):
    assert {section["document"]: section["sop_name"] for section in search.find_searchable(connection)} == {
        "HLT-01 v1.0": "Health Reimbursement", "MOT-01 v2.0": "Motor Claims", "REG-01 v1.0": "Claim Registration",
        "STS-01 v1.0": "Claim Status and Tickets", "SVC-01 v1.0": "Service Times",
    }


def test_a_file_name_without_the_usual_parts_is_used_whole():
    assert search.read_sop_name("theft_rules.pdf") == "theft rules"


def test_both_searches_read_the_name_of_the_sop(connection):
    sections = search.find_searchable(connection)
    scores = search.compare_keywords(sections, "registration")
    assert all(score > 0 for section, score in zip(sections, scores) if section["document"] == "REG-01 v1.0")
    assert index.text_to_embed(sections[0]).startswith("title: Health Reimbursement, 1. Purpose | text: ")


def test_amounts_stay_in_one_piece():
    assert search.split_words("FIR copy, ₹5,00,000") == ["fir", "copy", "5,00,000"]


def test_filler_words_and_word_endings_are_ignored():
    assert search.split_words("What now?") == []
    assert search.split_words("damaged") == search.split_words("damage")
    assert search.split_words("FIR") != search.split_words("fire")  # short words are left alone


def test_a_question_of_only_filler_words_gets_no_keyword_points(connection):
    assert max(search.compare_keywords(search.find_searchable(connection), "What now?")) == 0


def test_embeddings_are_made_once_and_again_only_for_changed_text(tmp_path, embedded):
    prepare_database(tmp_path / "test.db")
    with closing(connect(tmp_path / "test.db")) as connection:
        import_sops(connection)
        sections = search.find_searchable(connection)
        first = index.get_vectors(connection, sections)
        assert len(embedded) == 22
        import_sops(connection)  # the same SOPs again cost nothing
        assert (index.get_vectors(connection, sections) == first).all()
        assert len(embedded) == 22
        sections[3]["text"] += " A new sentence."
        index.get_vectors(connection, sections)
        assert len(embedded) == 23


def test_another_model_needs_new_embeddings(monkeypatch):
    before = index.fingerprint("same text")
    monkeypatch.setattr(config, "EMBEDDING_MODEL", "another-model")
    assert index.fingerprint("same text") != before


def test_missing_sops_are_reported(tmp_path, embedded):
    prepare_database(tmp_path / "empty.db")
    with closing(connect(tmp_path / "empty.db")) as connection, pytest.raises(ValueError, match="import_sops"):
        search.search(connection, "theft")


def read_questions(name):
    return read_csv(PROJECT_FOLDER / "tests" / name)


def test_every_section_has_two_practice_questions(connection):
    counts = Counter((row["document"], row["section"]) for row in read_questions("practice_sections.csv"))
    assert counts == {(s["document"], s["section"]): 2 for s in search.find_searchable(connection)}


def test_practice_questions_have_real_sources(connection):
    places = {(s["document"], s["section"]) for s in search.find_searchable(connection)}
    for question in read_questions("practice_questions.csv"):
        assert (question["kind"] == "covered") == bool(question["document"])
        if question["document"]:
            assert (question["document"], question["section"]) in places, question["id"]
