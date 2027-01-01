"""Shows how well search does on the practice questions. Use it before changing the relevance limit.

Run with: .venv\\Scripts\\python -m tests.practice_search   (uses the real AI: 1 call per question)
Edit here: what is shown. The questions are in tests/practice_questions.csv.

These questions are for choosing settings. The 41 questions in tests/expected/ are never used for
that, because a test you have tuned for no longer shows how the app does on new questions.
"""
from contextlib import closing
from pathlib import Path

from app import config
from app.database import connect, read_csv
from app.search.search import rank_sections

QUESTIONS_FILE = Path(__file__).parent / "practice_questions.csv"


def main() -> None:
    print(f"Relevance limit: {config.RELEVANCE_LIMIT}. Sections given to the AI: {config.SEARCH_RESULTS}\n")
    with closing(connect()) as connection:
        for question in read_csv(QUESTIONS_FILE):
            results = rank_sections(connection, question["question"])
            best = max(result["similarity"] for result in results)
            found = "passes" if best >= config.RELEVANCE_LIMIT else "stopped"
            if question["document"]:
                places = [(result["document"], result["section"]) for result in results]
                found += f", right section in place {places.index((question['document'], question['section'])) + 1}"
            print(f"{question['id']} {question['kind']:11} best similarity {best:.3f} {found:34} {question['question']}")


if __name__ == "__main__":
    main()
