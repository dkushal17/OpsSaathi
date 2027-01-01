"""Checks what happens when the AI works, fails or is slow. Needs no key and no internet.

Run with: .venv\\Scripts\\python -m pytest
Edit here: when you change the AI provider, or a message in app/assistant/llm.py.

Google's real library is used, but it talks to a small pretend server on this computer.
"""
import json
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import config
from app.assistant import llm

KEY = "pretend-key-123"
SEARCH_TOOL = {"type": "function", "name": "search", "description": "Search",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}}


class PretendAI:
    """Each request gets the next reply: (status, body). The last reply is repeated."""
    def __init__(self):
        self.replies, self.requests, self.delay, self.headers = [], [], 0, {}


@pytest.fixture
def ai(monkeypatch):
    pretend = PretendAI()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            pretend.requests.append(body)
            number = min(len(pretend.requests), len(pretend.replies)) - 1
            status, reply = pretend.replies[number]
            time.sleep(pretend.delay)
            data = json.dumps(reply).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for name, value in pretend.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass  # the app stopped waiting, as the slow test expects

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()  # 0.01: stop quickly
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("LLM_API_KEY", KEY)
    monkeypatch.setattr(llm, "load_dotenv", lambda *_: None)  # never read the real key in tests
    monkeypatch.setattr(config, "AI_RETRY_DELAY_SECONDS", 0.01)
    llm.get_client.cache_clear()
    yield pretend
    llm.get_client.cache_clear()
    server.shutdown()
    server.server_close()


def reply_with(*steps):
    return 200, {"id": "1", "object": "interaction", "status": "completed", "model": "m", "steps": list(steps)}


def text_step(text):
    return {"type": "model_output", "content": [{"type": "text", "text": text}]}


def failure(status, message="problem"):
    return status, {"error": {"code": status, "message": message, "status": "ERROR"}}


def message_of(action):
    with pytest.raises(llm.AIError) as caught:
        action()
    assert KEY not in "".join(traceback.format_exception(caught.value))
    return str(caught.value)


def ask_for_json():
    return llm.write_json("Be brief.", "Question", {"type": "object"})


def test_tool_choices_are_returned_but_not_run(ai):
    ai.replies = [reply_with({"type": "function_call", "id": "a", "name": "search", "arguments": {"query": "theft"}})]
    assert llm.choose_tools("Pick a tool.", "Stolen car?", [SEARCH_TOOL]) == [("search", {"query": "theft"})]
    assert ai.requests[0]["tools"][0]["name"] == "search"
    assert ai.requests[0]["generation_config"] == {"tool_choice": "any"}


def test_json_answers_are_read(ai):
    ai.replies = [reply_with(text_step('{"answer": "3 days"}'))]
    assert ask_for_json() == {"answer": "3 days"}
    assert ai.requests[0]["system_instruction"] == "Be brief."


def test_google_is_told_not_to_store_requests(ai):
    ai.replies = [reply_with(text_step("{}"))]
    ask_for_json()
    assert ai.requests[0]["store"] is False


def test_each_text_gets_its_own_embedding(ai):
    ai.replies = [(200, {"embeddings": [{"values": [1, 0]}, {"values": [0, 1]}]})]
    assert llm.embed(["stolen car", "late claim"]) == [[1, 0], [0, 1]]
    assert len(ai.requests[0]["requests"]) == 2


def test_mixed_up_embeddings_are_refused(ai):
    ai.replies = [(200, {"embeddings": [{"values": [1, 0]}]})]
    assert "wrong number" in message_of(lambda: llm.embed(["stolen car", "late claim"]))


def test_a_temporary_problem_is_tried_again(ai):
    ai.replies = [failure(503), reply_with(text_step('{"answer": "ok"}'))]
    assert ask_for_json() == {"answer": "ok"}
    assert len(ai.requests) == 2


@pytest.mark.parametrize("action", [ask_for_json, lambda: llm.embed(["text"])], ids=["answer", "embedding"])
def test_a_long_wait_suggested_by_google_is_not_followed(ai, action):
    ai.replies, ai.headers = [failure(503)], {"Retry-After": "4"}  # the real one was over 30
    start = time.monotonic()
    message_of(action)
    assert time.monotonic() - start < 4


@pytest.mark.parametrize("action", [ask_for_json, lambda: llm.embed(["text"])], ids=["answer", "embedding"])
@pytest.mark.parametrize("reply, expected, tries", [
    (failure(503), "has a problem right now", 3),
    (failure(429), "free limit", 3),
    (failure(400, "API key not valid."), "key was not accepted", 1),  # trying again can't help
    (failure(403), "key was not accepted", 1),
    (failure(404), "model was not found", 1),
    (failure(400), "refused the request (error 400)", 1),
])
def test_each_failure_has_a_clear_message(ai, action, reply, expected, tries):
    ai.replies = [reply]
    assert expected in message_of(action)
    assert len(ai.requests) == tries


@pytest.mark.parametrize("action", [ask_for_json, lambda: llm.embed(["text"])], ids=["answer", "embedding"])
def test_a_slow_ai_is_not_waited_for_forever(ai, monkeypatch, action):
    monkeypatch.setattr(config, "AI_TIMEOUT_SECONDS", 0.2)
    ai.replies, ai.delay = [reply_with(text_step("{}"))], 1
    assert "too long" in message_of(action)


@pytest.mark.parametrize("action", [ask_for_json, lambda: llm.embed(["text"])], ids=["answer", "embedding"])
def test_no_connection(ai, monkeypatch, action):
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "http://127.0.0.1:9")  # nothing listens here
    monkeypatch.setattr(config, "AI_TRIES", 1)  # Windows needs 2 seconds for each try
    llm.get_client.cache_clear()
    assert "could not be reached" in message_of(action)


def test_unreadable_answer(ai):
    ai.replies = [reply_with(text_step("Sure! Here it is"))]
    assert "could not be read" in message_of(ask_for_json)


def test_missing_key(ai, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY")
    llm.get_client.cache_clear()
    assert "LLM_API_KEY" in message_of(ask_for_json)
    assert ai.requests == []
