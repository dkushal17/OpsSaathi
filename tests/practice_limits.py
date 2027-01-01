"""Asks the real AI questions about amounts and days, and checks that the approved rules decide the answer.

Run with: .venv\\Scripts\\python -m tests.practice_limits   (uses the real AI: about 30 calls)
It takes about 2 minutes, because the free plan allows only some calls per minute.
Edit here: to try another way of asking about a limit. Take the expected words from the SOP first.

Part 1: unusual wordings. The AI should choose the rules tool itself.
Part 2: the AI is made to choose the wrong tool, to see whether the backup in code works.
These questions are for practice. The 41 questions in tests/expected/ are never used here.
"""
import sys
import time
from contextlib import closing

from app.assistant import answer
from app.database import connect

# Each question, and words that must be in the answer.
WORDINGS = [
    ("Is it true that a motor claim of 4 lakh needs two surveyors?", "No, it is not needed"),
    ("Above what amount is a second surveyor report needed?", "above ₹5,00,000"),
    ("Why does a 6 lakh car damage claim need a second surveyor report?", "Yes, it is needed"),
    ("The car repair bill came to ₹50,000. Can I skip the surveyor report?", "Yes, it is needed"),
    ("Hospital claim is ₹4,99,999. Should I chase the medical officer's report?", "No, it is not needed"),
    ("Patient wants 1.5 lakh back. PAN card or not?", "Yes, it is needed"),
    ("A colleague says theft claims under 1 lakh don't need an FIR. Correct?", "Yes, it is needed"),
    ("Hospital discharge was 15 days ago. Still in time to report?", "claim is 15 days"),
    ("The customer told us 5 days after the car accident. Is that late?", "claim is 3 days"),
    ("The car was stolen two weeks back. Can the customer still report it?", "claim is 3 days"),
    ("Accident on 1 December 2026, reported on 4 December 2026, own car. In time?", "claim is in time"),
    ("Discharged on 1 December 2026, told us on 17 December 2026. Too late?", "claim is late"),
]
WRONG_TOOL = [  # the limit that staff must be shown
    ("Is it true that a motor claim of 4 lakh needs two surveyors?", "claims above ₹5,00,000: Second surveyor report"),
    ("Does a motor claim of exactly five lakh need a second surveyor report?",
     "claims above ₹5,00,000: Second surveyor report"),
    ("Is a PAN card copy needed for a health claim of ₹1,00,000?", "claims above ₹1,00,000: PAN card copy"),
    ("Hospital discharge was 15 days ago. Still in time to report?", "Please tell me the date"),
    ("The customer told us 5 days after the car accident. Is that late?", "Please tell me the date"),
]
STILL_SEARCH = [  # nothing to compare, so the AI may answer from the SOP
    ("What can we accept if the customer lost the second car key?", "I don't know"),
    ("The hospital bill is only a xerox. Can I accept it?", "original"),
    ("What do I tell the customer if some papers for a car claim have not come?", "missing"),
    ("How soon after leaving hospital must the patient tell us?", "15 days"),
]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    written = []  # fills up whenever the AI is asked to write an answer
    write_json, choose_tools = answer.write_json, answer.choose_tools
    answer.write_json = lambda *details: written.append(1) or write_json(*details)
    with closing(connect()) as connection:
        def check(question: str, expected: str, ai_writes: bool) -> bool:
            for _ in range(3):
                written.clear()
                result = answer.answer_question(connection, question)
                if "free limit" not in result.text:
                    break
                print("...    free limit per minute reached, waiting 30 seconds")
                time.sleep(30)
            text = result.text
            passed = expected.lower() in text.lower() and bool(written) == ai_writes
            print(f"{'pass' if passed else 'FAIL'}  {question}\n      {text.splitlines()[0]}")
            return passed

        print("Part 1: the AI chooses the tool")
        results = [check(question, expected, ai_writes=False) for question, expected in WORDINGS]
        results += [check(question, expected, ai_writes=True) for question, expected in STILL_SEARCH]

        print("\nPart 2: the wrong tool on purpose. Code must show the approved limit")
        for question, expected in WRONG_TOOL:
            answer.choose_tools = lambda *_, query=question: [("search_sops", {"query": query, "topic": "claims work"})]
            results.append(check(question, expected, ai_writes=True))
        answer.choose_tools = choose_tools
    print(f"\n{sum(results)} of {len(results)} passed")


if __name__ == "__main__":
    main()
