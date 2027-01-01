#!/usr/bin/env bash
# Sets up and starts OpsSaathi on Mac and Linux. Run it from a terminal: bash run.sh
# The first run installs the libraries, so it takes some minutes. After that it starts quickly.
set -e
cd "$(dirname "$0")"

if [ ! -x .venv/bin/python ]; then
    if ! command -v python3.11 > /dev/null; then
        echo "Python 3.11 is needed. Get it from https://www.python.org/downloads/ and run this again."
        exit 1
    fi
    python3.11 -m venv .venv
fi

# Installs only what is missing, so an interrupted first run is repaired here.
echo "Checking the libraries..."
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt

if [ ! -f .env ] && [ -z "$LLM_API_KEY" ]; then
    cp .env.example .env
    echo "I created the file .env. Put your Gemini key in it, after LLM_API_KEY=, and run this again."
    echo "A free key: https://aistudio.google.com/apikey"
    exit 1
fi

echo "Starting. The app opens in your browser. Press Ctrl+C here to stop it."
.venv/bin/python -m streamlit run streamlit_app.py --server.address localhost
