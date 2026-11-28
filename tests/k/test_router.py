"""Routing of hard questions to Claude, and honest fallbacks."""

import json
import subprocess

import pytest

from openjarvis.k import router


@pytest.fixture(autouse=True)
def k_home(tmp_path, monkeypatch):
    monkeypatch.setenv("K_HOME", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")


@pytest.mark.parametrize("text", ["hello", "thanks", "tell me a joke", "good morning k", "k yes"])
def test_chatter_stays_local(text):
    assert router.classify(text).tier == router.LOCAL


@pytest.mark.parametrize(
    "text",
    ["Who was the first person to walk on the moon?", "What is the capital of Australia?",
     "How many people live in Indonesia these days?"],
)
def test_factual_goes_to_haiku(text):
    assert router.classify(text).tier == router.HAIKU


def test_summaries_and_drafts_go_to_sonnet():
    assert router.classify("Draft an email to my landlord about the broken aircon").tier == router.SONNET


def test_long_research_goes_to_opus():
    assert router.classify("Write a report on the history of the Bandung tech scene").tier == router.OPUS


def test_unsure_local_answer_detected():
    assert router.local_answer_unsure("Who won the 1998 World Cup final?", "I'm not sure about that.")
    assert not router.local_answer_unsure("Who won the 1998 World Cup final?", "France won, 3-0.")
    assert not router.local_answer_unsure("hi", "I'm not sure")


def _runner(stdout="", code=0, stderr="", seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, code, stdout, stderr)
    return run


def _claude(monkeypatch):
    monkeypatch.setattr(router, "find_claude", lambda p="": "/bin/claude")


def test_success_splits_spoken_and_full(monkeypatch):
    _claude(monkeypatch)
    seen = []
    out = json.dumps({"result": "Canberra, sir.\n\nIt became the capital in 1913.", "total_cost_usd": 0.001})
    res = router.ask_claude("capital of Australia?", router.HAIKU, runner=_runner(out, seen=seen))
    assert res.ok and res.spoken == "Canberra, sir." and "1913" in res.full
    cmd, kw = seen[0]
    assert "--model" in cmd and "haiku" in cmd
    assert "ANTHROPIC_API_KEY" not in kw["env"]


def test_missing_claude_reports_missing(monkeypatch):
    monkeypatch.setattr(router, "find_claude", lambda p="": None)
    res = router.ask_claude("q", router.HAIKU)
    assert not res.ok and res.problem == "missing"
    assert "isn't installed" in router.fallback_line(res.problem)


def test_usage_limit_starts_cooldown(monkeypatch):
    _claude(monkeypatch)
    out = json.dumps({"is_error": True, "result": "Claude usage limit reached"})
    res = router.ask_claude("q", router.SONNET, runner=_runner(out, code=1))
    assert res.problem == "limit"
    again = router.ask_claude("q", router.SONNET, runner=_runner("never"))
    assert again.problem == "limit"


def test_timeout_is_reported(monkeypatch):
    _claude(monkeypatch)

    def run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    assert router.ask_claude("q", router.HAIKU, runner=run).problem == "timeout"


def test_all_brain_never_stays_local():
    assert router.classify("hello", "all").tier == router.HAIKU
    assert router.classify("my cat is called Tom and is orange", "all").tier == router.SONNET
    assert router.classify("write a report on bandung", "all").tier == router.OPUS
    assert router.classify("hello", "hybrid").tier == router.LOCAL


def test_brain_down_lines_are_honest():
    assert "no local brain" in router.brain_down_line("limit")


class _FakeProc:
    def __init__(self, lines, code=0):
        self.stdout = iter(lines)
        self.stderr = None
        self.returncode = code

    def wait(self):
        return self.returncode

    def kill(self):
        pass


def _delta(t):
    return json.dumps({"type": "stream_event", "event": {"type": "content_block_delta",
                                                          "delta": {"type": "text_delta", "text": t}}}) + "\n"


def test_stream_speaks_sentences_as_they_complete(monkeypatch):
    _claude(monkeypatch)
    lines = [_delta("Neil Armstrong, sir. "), _delta("He stepped out in 1969"), _delta(". Quite a stroll.\n\nMore detail here."),
             json.dumps({"type": "result", "result": "Neil Armstrong, sir. He stepped out in 1969. Quite a stroll.\n\nMore detail here.",
                         "total_cost_usd": 0.001}) + "\n"]
    said = []
    res = router.stream_claude("q", router.HAIKU, said.append, popen=lambda *a, **k: _FakeProc(lines))
    assert said == ["Neil Armstrong, sir.", "He stepped out in 1969."]
    assert res.ok and res.streamed and "More detail" in res.full


def test_stream_failure_is_reported(monkeypatch):
    _claude(monkeypatch)
    res = router.stream_claude("q", router.HAIKU, lambda s: None,
                               popen=lambda *a, **k: _FakeProc([], code=1))
    assert not res.ok
