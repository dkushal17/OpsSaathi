"""Shows how well search does on the practice questions. Use it before changing a search setting.

For the relevance limit: .venv\\Scripts\\python -m tests.practice_search
Two questions for every SOP section: .venv\\Scripts\\python -m tests.practice_search sections
It makes 1 embedding per question. Wait a minute between the two, as the free plan allows 100 a minute.
Edit here: what is shown. The questions are in tests/practice_questions.csv and tests/practice_sections.csv.

These questions are for choosing settings. The 41 questions in tests/expected/ are never used for
that, because a test you have tuned for no longer shows how the app does on new questions.
"""
import sys
from contextlib import closing
from pathlib import Path

from app import config
from app.database import connect, read_csv
from app.search.search import rank_sections

TESTS_FOLDER = Path(__file__).parent


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    name = "practice_sections.csv" if sys.argv[1:] == ["sections"] else "practice_questions.csv"
    places = []  # where the right section came, for each question that the SOPs answer
    print(f"Relevance limit: {config.RELEVANCE_LIMIT}. Sections given to the AI: {config.SEARCH_RESULTS}\n")
    with closing(connect()) as connection:
        for question in read_csv(TESTS_FOLDER / name):
            results = rank_sections(connection, question["question"])
            best = max(result["similarity"] for result in results)
            found = "passes" if best >= config.RELEVANCE_LIMIT else "stopped"
            if question["document"]:
                order = [(result["document"], result["section"]) for result in results]
                places.append(order.index((question["document"], question["section"])) + 1)
                found += f", right section in place {places[-1]}"
            kind = question.get("kind", "covered")  # practice_sections.csv has only covered questions
            print(f"{question['id']} {kind:11} best similarity {best:.3f} {found:34} {question['question']}")
    top_5 = sum(place <= 5 for place in places)
    read_by_ai = sum(place <= config.SEARCH_RESULTS for place in places)
    print(f"\nThe SOPs answer {len(places)} of these questions. The right section came first for {places.count(1)}, "
          f"in the top 5 for {top_5}, and the AI gets to read it for {read_by_ai}.")


if __name__ == "__main__":
    main()
