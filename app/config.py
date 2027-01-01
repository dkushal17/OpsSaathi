"""All settings in one place.

Used by: every other file in app/.
Edit here: file locations, the demo user, AI model names, time limits and search settings.
Never put API keys here. They belong in .env.
"""
from pathlib import Path

PROJECT_FOLDER = Path(__file__).resolve().parent.parent

SAMPLE_DATA_FOLDER = PROJECT_FOLDER / "data" / "seed"
SOP_FOLDER = PROJECT_FOLDER / "data" / "sops"
RULES_FILE = PROJECT_FOLDER / "data" / "rules.csv"
DATABASE_FILE = PROJECT_FOLDER / "data" / "opssaathi.db"

STAFF_NAME = "manager_1"        # the user in the terminal, and the first one on the screen. All users: permissions.py
ACTION_EXPIRES_MINUTES = 15    # after that, a waiting change can't be confirmed any more

QUESTIONS_PER_SESSION = 20  # on the chat screen, so that one visitor can't use up the free AI limit
LONGEST_QUESTION = 500      # letters

AI_MODEL = "gemini-3.5-flash-lite"       # reads questions and writes answers
EMBEDDING_MODEL = "gemini-embedding-2"   # turns text into numbers for meaning search
EMBEDDING_SIZE = 768                     # numbers per text; Google suggests 768, 1536 or 3072
AI_TIMEOUT_SECONDS = 8                   # for each try; most calls take 1 to 4
AI_TRIES = 3                             # the first try, plus two more after a temporary error
AI_RETRY_DELAY_SECONDS = 1               # the wait before the second try; it doubles after that

SEARCH_RESULTS = 8       # how many SOP sections the AI gets to read, of the 22 it may see
MEANING_WEIGHT = 3       # meaning search counts this many times as much as keyword search
RELEVANCE_LIMIT = 0.60   # below this similarity, nothing useful was found (chosen with tests/practice_search.py)
