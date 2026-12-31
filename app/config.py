"""All settings in one place.

Used by: every other file in app/.
Edit here: file locations now; model names, limits and expiry times in later stages.
Never put API keys here. They belong in .env.
"""
from pathlib import Path

PROJECT_FOLDER = Path(__file__).resolve().parent.parent

SAMPLE_DATA_FOLDER = PROJECT_FOLDER / "data" / "seed"
SOP_FOLDER = PROJECT_FOLDER / "data" / "sops"
RULES_FILE = PROJECT_FOLDER / "data" / "rules.csv"
DATABASE_FILE = PROJECT_FOLDER / "data" / "opssaathi.db"
