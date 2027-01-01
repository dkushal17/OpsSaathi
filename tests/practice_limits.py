"""Asks the real AI questions about amounts and days, and checks that the approved rules decide the answer.

Run with: .venv\\Scripts\\python -m tests.practice_limits   (uses the real AI: about 60 calls)
It takes about 5 minutes, because the free plan allows only some calls per minute.
Edit here: to try another way of asking about a limit. Take the expected words from the SOP first.

Part 1: unusual wordings. The AI should choose the rules tool itself.
Part 2: the AI is made to choose the wrong tool, to see whether the backup in code works.
Part 3: staff ask whether something they believe is right, or who handles a document.
Part 4: a general question gets only the time limit. A question about one claim must ask for its dates.
Part 5: "Is this document enough?" must get the whole list. "Is it needed?" must still get a yes or no.
Only part 4 or 5: .venv\\Scripts\\python -m tests.practice_limits 5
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
    ("The car repair bill came to ₹50,000. Can I skip the surveyor report?", "needed for claims of ₹50,000 and above"),
    ("Hospital claim is ₹4,99,999. Should I chase the medical officer's report?", "No, it is not needed"),
    ("Patient wants 1.5 lakh back. PAN card or not?", "Yes, it is needed"),
    ("A colleague says theft claims under 1 lakh don't need an FIR. Correct?", "Yes, it is needed"),
    ("Hospital bill of 7 lakh. Do we need a medical officer's report?", "Do not ask the customer for it"),
    ("Hospital discharge was 15 days ago. Still in time to report?", "claim is 15 days"),
    ("The customer told us 5 days after the car accident. Is that late?", "claim is 3 days"),
    ("His car was stolen 2 days ago. He can still report it, right?", "Please tell me the date"),
    ("The car was stolen two weeks back. Can the customer still report it?", "claim is 3 days"),
    ("Accident on 1 December 2026, reported on 4 December 2026, own car. In time?", "claim is in time"),
    ("Discharged on 1 December 2026, told us on 17 December 2026. Too late?", "claim is late"),
]
WRONG_TOOL = [  # the limit that staff must be shown
    ("Is it true that a motor claim of 4 lakh needs two surveyors?", "claims above ₹5,00,000: Second surveyor report"),
    ("Does a motor claim of exactly five lakh need a second surveyor report?",
     "claims above ₹5,00,000: Second surveyor report"),
    ("Do we take a PAN card copy for a hospital bill of ₹95,000?", "claims above ₹1,00,000: PAN card copy"),
    ("Hospital discharge was 15 days ago. Still in time to report?", "Please tell me the date"),
    ("The customer told us 5 days after the car accident. Is that late?", "Please tell me the date"),
]
STILL_SEARCH = [  # nothing to compare, so the AI may answer from the SOP
    ("What can we accept if the customer lost the second car key?", "I don't know"),
    ("The hospital bill is only a xerox. Can I accept it?", "original"),
    ("What do I tell the customer if some papers for a car claim have not come?", "missing"),
]

BELIEFS = [  # how the answer must start
    ("Can the same surveyor write both surveyor reports?", "No"),
    ("Will the hospital send us the medical officer's report?", "No"),
    ("Should I ask the customer for a PAN card on a ₹90,000 hospital claim?", "No, it is not needed"),
    ("Do I ask for the FIR copy in a theft claim?", "Yes"),
    ("A colleague says we can close a claim after 10 days without papers. True?", "No"),
    ("I was told photocopied bills are fine. Correct?", "No"),
    ("My manager says we have 10 working days to pay an approved claim. Right?", "No"),
    ("I heard customers have 30 days to tell us after hospital discharge. True?", "No"),
    ("I think we pay approved claims within 5 working days. Is that right?", "Yes"),
    ("Someone told me patients get 15 days after discharge to report. Right?", "Yes"),
    ("Someone said a stolen bike can be reported within 10 days. Correct?", "No, the limit is not 10 days"),
    ("A colleague told me a car accident must be reported in 3 days. Is that right?", "Yes, the limit is 3 days"),
    ("I was told hospital claims can be reported within 20 days. True?", "No, the limit is not 20 days"),
]

ASK_DATES = "Please tell me"
GENERAL = [  # the limit that must be in the answer, without asking for dates
    ("Within how many days must a stolen bike be reported?", "3 days"),
    ("What is the time limit for telling us about a car crash?", "3 days"),
    ("How long does a patient have to report a claim after discharge?", "15 days"),
    ("gaadi chori hone ke kitne din ke andar report karna hai?", "3 days"),
    ("By when should customers report damage to their own car?", "3 days"),
    ("How soon after leaving hospital must the patient tell us?", "15 days"),
]
ONE_CLAIM = [  # dates are needed, so the app must ask
    ("Is this health claim too late?", ASK_DATES),
    ("Can this customer still report his stolen car?", ASK_DATES),
    ("The customer's car accident claim came in today. Is it on time?", ASK_DATES),
]

YES_NEEDED = "Yes, it is needed"
ENOUGH = [  # another document that must be in the answer. Any "Yes, ..." would sound like "yes, it is enough"
    ("Is a garage quotation enough for a small repair claim?", "RC copy"),
    ("I have the FIR copy for a stolen bike. Is that all we need?", "Both vehicle keys"),
    ("Will the discharge summary alone do for a hospital claim?", "Original bills"),
    ("Is the claim form sufficient for a car damage claim of 30000?", "Driving licence copy"),
    ("Only the RC copy has come for a theft claim. Is that okay?", "FIR copy"),
    ("Customer gave the claim form and nothing else for his hospital claim. Fine?", "Photo ID"),
    ("For a car theft, are the two keys sufficient?", "FIR copy"),
    ("Is only a PAN card okay for a 2 lakh hospital claim?", "Original bills"),
    ("Repair estimate is in for a car damage claim. Can we go ahead with just that?", "RC copy"),
]
ONE_DOCUMENT = [
    ("Is the discharge summary required for a hospital claim?", YES_NEEDED),
    ("Must we collect the RC copy when a bike is stolen?", YES_NEEDED),
    ("Do I need a repair estimate for a small car repair?", YES_NEEDED),
]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)  # show each result at once
    written = []  # fills up whenever the AI is asked to write an answer
    write_json, choose_tools = answer.write_json, answer.choose_tools
    answer.write_json = lambda *details: written.append(1) or write_json(*details)
    with closing(connect()) as connection:
        def check(question: str, expected: str, ai_writes: bool | None, forbidden: str = "") -> bool:
            for _ in range(3):
                written.clear()
                result = answer.answer_question(connection, question)
                if "free limit" not in result.text:
                    break
                print("...    free limit per minute reached, waiting 30 seconds")
                time.sleep(30)
            else:  # still refused after every wait: this is no wrong answer, so stop
                sys.exit("Stopped: the free limit for today is probably reached. Try again tomorrow.")
            text = result.text
            if forbidden:  # the first half of parts 4 and 5
                passed = expected.lower() in text.lower() and forbidden not in text
            elif ai_writes is None:  # part 3: only the start of the answer matters
                passed = text.startswith(expected)
            else:
                passed = expected.lower() in text.lower() and bool(written) == ai_writes
            print(f"{'pass' if passed else 'FAIL'}  {question}\n      {text.splitlines()[0]}")
            return passed

        def part_4() -> list[bool]:
            print("\nPart 4: a general question, or one claim?")
            return ([check(question, expected, ai_writes=None, forbidden=ASK_DATES) for question, expected in GENERAL]
                    + [check(question, expected, ai_writes=False) for question, expected in ONE_CLAIM])

        def part_5() -> list[bool]:
            print("\nPart 5: is one document enough, or is it needed?")
            return ([check(question, expected, ai_writes=None, forbidden="Yes,") for question, expected in ENOUGH]
                    + [check(question, expected, ai_writes=False) for question, expected in ONE_DOCUMENT])

        if sys.argv[1:] in (["4"], ["5"]):
            results = part_4() if sys.argv[1] == "4" else part_5()
            print(f"\n{sum(results)} of {len(results)} passed")
            return
        print("Part 1: the AI chooses the tool")
        results = [check(question, expected, ai_writes=False) for question, expected in WORDINGS]
        results += [check(question, expected, ai_writes=True) for question, expected in STILL_SEARCH]

        print("\nPart 2: the wrong tool on purpose. Code must show the approved limit")
        for question, expected in WRONG_TOOL:
            answer.choose_tools = lambda *_, query=question: [("search_sops", {"query": query, "topic": "claims work"})]
            results.append(check(question, expected, ai_writes=True))
        answer.choose_tools = choose_tools

        print("\nPart 3: is it right what staff believe, and who handles a document?")
        results += [check(question, expected, ai_writes=None) for question, expected in BELIEFS]
        results += part_4() + part_5()
    print(f"\n{sum(results)} of {len(results)} passed")


if __name__ == "__main__":
    main()
