"""The only file that talks to the AI service (Gemini).

Used by: nothing yet; search and answers will use it in the next steps of Stage 3.
Edit here: to change the AI provider, or the messages shown when the AI fails.
Model names and time limits are in app/config.py. The key is read from .env and never printed.

Check your key and connection with: .venv\\Scripts\\python -m app.assistant.llm
"""
import json
import os
from functools import cache

import httpx2
from dotenv import load_dotenv
from google import genai
from google.genai import _interactions, errors, types

from app import config

# Google's library raises one family of errors for answers and another for embeddings. The first
# family is only in _interactions, which may move in a new version: run test_llm.py after an upgrade.
AI_FAILURES = (_interactions.APIError, errors.APIError, httpx2.HTTPError)
TIMEOUTS = (_interactions.APITimeoutError, httpx2.TimeoutException)


class AIError(Exception):
    """The AI could not be used. The message is written for staff and is safe to show."""


def choose_tools(instructions: str, text: str, tools: list[dict]) -> list[tuple[str, dict]]:
    """Ask the AI which tools to use. Returns their names and details. Nothing is run here."""
    reply = ask(instructions, text, tools=tools, generation_config={"tool_choice": "any"})
    return [(step.name, step.arguments or {}) for step in reply.steps if step.type == "function_call"]


def write_json(instructions: str, text: str, schema: dict) -> dict:
    """Ask the AI for an answer with fixed fields, so that code can check it."""
    answer_format = {"type": "text", "mime_type": "application/json", "schema": schema}
    reply = ask(instructions, text, response_format=answer_format)
    try:
        return json.loads(reply.output_text or "")
    except json.JSONDecodeError as error:
        raise AIError("The AI gave an answer that could not be read. Please try again.") from error


def embed(texts: list[str]) -> list[list[float]]:
    """Turn each text into a list of numbers. Texts with a similar meaning get similar numbers."""
    # Each text needs its own Content. Plain strings would be mixed into one single result.
    contents = [types.Content(parts=[types.Part(text=text)]) for text in texts]
    settings = types.EmbedContentConfig(output_dimensionality=config.EMBEDDING_SIZE)
    client = get_client()
    try:
        reply = client.models.embed_content(model=config.EMBEDDING_MODEL, contents=contents, config=settings)
    except AI_FAILURES as error:
        raise AIError(explain(error)) from error
    vectors = [item.values for item in reply.embeddings or []]
    if len(vectors) != len(texts):
        raise AIError("The AI returned the wrong number of embeddings. Please try again.")
    return vectors


def ask(instructions: str, text: str, **settings):
    """Send one request to the AI model and return its whole reply."""
    client = get_client()
    try:
        # Google keeps requests by default. store=False switches that off.
        return client.interactions.create(
            model=config.AI_MODEL, system_instruction=instructions, input=text, store=False, **settings
        )
    except AI_FAILURES as error:
        raise AIError(explain(error)) from error


@cache
def get_client() -> genai.Client:
    """Connect once and reuse the connection. Google's library does the retries."""
    load_dotenv(config.PROJECT_FOLDER / ".env")
    key = os.environ.get("LLM_API_KEY", "").strip()
    if not key:
        raise AIError("The AI key is missing. Add LLM_API_KEY to the .env file.")
    retries = types.HttpRetryOptions(attempts=config.AI_TRIES, initial_delay=config.AI_RETRY_DELAY_SECONDS)
    options = types.HttpOptions(timeout=config.AI_TIMEOUT_SECONDS * 1000, retry_options=retries)  # milliseconds
    return genai.Client(api_key=key, http_options=options)


def explain(error: Exception) -> str:
    """Turn a technical error into a message that says what to do."""
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    if isinstance(error, TIMEOUTS):
        return "The AI took too long to answer. Please try again."
    if status in (401, 403) or (status == 400 and "api key" in str(error).lower()):
        return "The AI key was not accepted. Check LLM_API_KEY in the .env file."
    if status == 404:
        return f"The AI model was not found. Check {config.AI_MODEL} and {config.EMBEDDING_MODEL} in app/config.py."
    if status == 429:
        return "The AI's free limit has been reached. Wait a minute and try again. If it continues, try tomorrow."
    if status is None:
        return "The AI service could not be reached. Check the internet connection."
    if status >= 500:
        return "The AI service has a problem right now. Please try again in a minute."
    return f"The AI service refused the request (error {status})."


if __name__ == "__main__":
    try:
        reply = write_json("Follow the request exactly.", "Set ready to true.",
                           {"type": "object", "properties": {"ready": {"type": "boolean"}}, "required": ["ready"]})
        print(f"{config.AI_MODEL} answered: {reply}")
        print(f"{config.EMBEDDING_MODEL} returned {len(embed(['stolen car'])[0])} numbers")
    except AIError as error:
        print(f"Not working: {error}")
