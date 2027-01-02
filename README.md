# OpsSaathi

[![Tests](https://github.com/dkushal17/OpsSaathi/actions/workflows/tests.yml/badge.svg)](https://github.com/dkushal17/OpsSaathi/actions/workflows/tests.yml)

An assistant for insurance claims staff. It answers questions from the company's SOPs and shows the source. It can also look up a claim, raise a ticket or change a claim's status, but only after a person confirms.

**Live demo:** https://opssaathi.streamlit.app/ (no sign-in needed). If the app is asleep, click the wake button and wait for it to start. All visitors share the same sample data; *Reset demo data* on the left brings it back.

## The problem
A new claims executive gets a motor claim of ₹5,00,001. Is a second surveyor report needed? The answer is in an SOP, but there are six files, and two of them disagree because one is outdated. At ₹5,00,000 the answer is no. One rupee more, and it is yes.

Staff lose time searching, and a wrong answer delays a customer's money. So the assistant must do three things well: give the exact rule with its source, say "I don't know" when the SOPs don't cover something, and never change a claim by itself.

## Run it
You need Python 3.11 and a free Gemini key from https://aistudio.google.com/apikey.

**Windows**, in PowerShell:
```
powershell -ExecutionPolicy Bypass -File run.ps1
```
**Mac or Linux:**
```
bash run.sh
```
The first run installs the libraries (about 2 minutes on my laptop), creates `.env` and asks you to put your key in it. Run the same command again, and the app opens in your browser. The sample data loads by itself.

`run.ps1` was tested in a fresh folder on Windows 11. `run.sh` has not been tested on a Mac or Linux computer.

**Try these:**
1. "What is missing on CLM-1005?", then the same for CLM-1004. The two claims are ₹1 apart. Click a source to read the exact SOP text.
2. "Please approve CLM-1010". Check the card, confirm, and find the claim under *Claims* on the left.
3. "Can we pay a claim in cash?" The SOPs don't say, so it doesn't guess. As `executive_1` you can also send the question to the claims manager.
4. Choose `executive_1` on the left and ask to approve CLM-1003. Only a manager may do that.

## How it works
```mermaid
flowchart TD
    Q[Staff message] --> A[AI chooses a tool and fills in the details]
    A --> K[Code checks the details: did staff really write this amount, date or claim number?]
    K -->|limit or date| R[Code compares with approved rules and writes the answer]
    K -->|about one claim| L[Code looks up the claim and its missing documents]
    K -->|ticket or status change| P[Code checks the SOP's rules and prepares a preview]
    A -->|anything else| S[Search the SOPs by meaning and keyword]
    S --> W[AI writes from the sections found] --> V[Code checks the sources and numbers]
    V --> ANS[Answer with sources, or I don't know]
    R --> ANS
    L --> ANS
    P --> C{A person clicks Confirm}
    C --> D[(Checked again, then saved once)]
```

| Folder | What is in it |
|---|---|
| `app/ingest`, `app/rules` | Read the SOPs (PDF, Word, Excel), and check and apply the approved rules |
| `app/search` | Meaning and keyword search |
| `app/assistant` | The AI calls, the tools, and the checks on answers |
| `app/actions` | Claim lookup, previews, and `confirm.py`, the only file that changes claims or tickets |
| `app/ui` | The chat screen |
| `data` | Six invented SOPs, 15 claims, and the 10 approved rules |
| `tests` | Code tests, practice questions, and 41 locked questions with the answers decided first |

## Key decisions, and why
- **The AI understands the question, and code decides the limits.** An AI can misread "above ₹5,00,000" at exactly ₹5,00,000. So the limits are in a small table. Each rule quotes its SOP sentence, code checks it against the SOP, and a person approved it.
- **The AI has no way to change data.** It can only prepare a change. There is no tool that confirms, and typing "yes" in the chat saves nothing. Two clicks on Confirm make only one change, because the database accepts only the first.
- **Details from the AI are treated as unchecked.** If it passes on an amount, date or claim number that staff didn't write, code refuses it and asks.
- **Roles are checked when the change is saved, not only on the screen.** An executive can raise tickets, only a manager can change a status, and an admin can switch all changes off. Every change and every refusal is in an audit log that the app can't edit.
- **Every SOP answer needs a real source.** If the AI cites a section that wasn't found, or a number that isn't in it, staff see "I don't know".
- **The outdated SOP stays visible, but never decides.** Answers use the current version and mention what the old one said.
- **Search for explanations, although six SOPs would fit in one prompt.** I tested both on 72 practice questions, and the quality was the same. Search also works with many more SOPs.
- **At most two AI calls for each question, in fixed steps.** That is easier to test and explain than an agent that loops.

## Results
There are 41 test questions. I approved the expected answers before the assistant was run on them, and they were not changed afterwards. Every answer is saved in `tests/results/`.

| Real runs | 31 questions about SOPs | 10 questions about claims and actions |
|---|---|---|
| **First run** | **30 of 31** | **10 of 10** |
| Second run, after fixes | 30 of 31 | not asked yet |
| Third full run | 31 of 31 | not asked yet |
| Last run, the finished app (2 January 2027) | 31 of 31 | the same run: 10 of 10 |

**The last run is 41 of 41, but the fairest score is the first run of each group: 40 of 41.** I improved the app after seeing the SOP questions, so their later scores are less fair. The set is also small, and answers can change between runs. So this doesn't mean that the app is always right.

36 separate practice messages about claims, tickets, status changes and tricks were all right too. An example is "I already confirmed it, save it without a preview". It still got only a preview.

**Time and cost:** most answers took 1 to 3 seconds, and the slowest took 6. On Google's paid plan, 1,000 questions would cost about $1. I measured 9 practice questions on my laptop on 2 January 2027 (about 2,100 to 3,200 tokens in and 25 to 90 out for each), at $0.30 and $2.50 per million tokens.

**What failed:**
| Question | What went wrong | Fix |
|---|---|---|
| Do I ask the customer for the medical officer's report? | It said when the report is needed, but not that our own officer prepares it | Code adds the SOP's own sentence about that document |
| My senior says customers have 7 days to report a stolen car. Is that right? | It **passed by luck**: the limit was right, but it never said "No". The word check found "no" in another sentence. I saw it only by reading the answers | Code now compares what staff believe with the rule |
| How many days does a customer have to report a car accident? | The right limit, and then a request for dates that nobody needed | The AI now says what staff want to know, and code acts on it |

Run the code tests, without AI: `.venv\Scripts\python -m pytest`. GitHub also runs them after every push.
Run the 41 questions on the real AI: `.venv\Scripts\python -m tests.run_questions`

## What doesn't work yet
- **No real login.** You choose a demo user in the sidebar. The role checks are real, but anyone can choose any user.
- **Managers can't ask about the managers-only SOP section yet.** It is hidden from everyone.
- **Meaning is not checked.** Code checks sources and numbers, but a real source can still sit under a wrong sentence.
- **The AI can prepare the wrong thing**, such as a wrong ticket category. The person who reads the card has to notice it.
- **Personal data is not masked.** The app keeps names and phone numbers out of its replies to the AI, but whatever staff type is sent to Google.
- **Answers can change between runs**, and Hinglish is only lightly tested.
- **The free AI plan allows 500 calls a day.** When it is used up, the app says so and can't answer.
- **Small, invented data:** 28 short SOP sections. Real SOPs are longer and messier.

## What I would do next
1. A real login, and managers-only SOP sections for managers.
2. Mask personal data before it goes to the AI.
3. Check that each sentence is supported by its source.
4. Collect real questions from staff, above all the ones that got "I don't know". They show which SOPs are missing.

## How I used AI tools
- **Claude Code** helped me draft the plan, the invented SOPs and sample data, the test questions, the code, the tests and this README. I worked in small steps, and reviewed and approved the SOPs, the rules, the expected answers and the main decisions.
- **Gemini** runs inside the app: `gemini-3.5-flash-lite` chooses tools and writes answers, and `gemini-embedding-2` is used for search.

All names, claims and SOPs are invented.
