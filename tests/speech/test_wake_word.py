"""Hands-free mode: wake-phrase matching, spoken-text cleanup and the listen loop."""

from __future__ import annotations

import io
import struct
import sys
import wave
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from openjarvis.cli import _voice_chat
from openjarvis.cli._voice_chat import (
    VOICE_EXIT,
    VoiceSession,
    read_wake_input,
    speech_text,
)
from openjarvis.k.persona import K_SOUL, ensure_k_persona
from openjarvis.speech._stubs import TranscriptionResult
from openjarvis.speech.voice_io import record_utterance
from openjarvis.speech.wake_word import is_meaningful_command, match_wake_phrase

WAKE = "Hey K, Okay K"


@pytest.mark.parametrize(
    ("heard", "command"),
    [
        ("Hey K, what's the weather?", "what's the weather?"),
        ("Hey, Kay.", ""),
        ("hi kay", ""),
        ("Okay K text Mum I'm late", "text Mum I'm late"),
        ("OK, K. Open Safari.", "Open Safari."),
        ("Um, hey K. Open Safari.", "Open Safari."),
        ("Yeah, hey K, play music", "play music"),
    ],
)
def test_wake_phrase_matches_whisper_spellings(heard, command):
    match = match_wake_phrase(heard, WAKE)
    assert match is not None
    assert match.command == command


@pytest.mark.parametrize(
    "heard",
    [
        "I told her hey K is great",
        "Hey Kate.",
        "Thank you.",
        "Okay, let's go",
        "",
    ],
)
def test_wake_phrase_ignores_other_speech(heard):
    assert match_wake_phrase(heard, WAKE) is None


def test_wake_phrase_is_configurable():
    assert match_wake_phrase("Hey Jarvis, lights", "Hey Jarvis").command == "lights"
    assert match_wake_phrase("Hey K, lights", "Hey Jarvis") is None


def test_meaningful_command():
    assert is_meaningful_command("open safari")
    assert not is_meaningful_command(" . ")
    assert not is_meaningful_command("uh")


def test_speech_text_strips_markdown():
    reply = (
        "## Weather\n\nIt's **sunny**, sir.\n\n- High of 21\n- Low of 12\n\n"
        "See [the forecast](https://example.com).\n\n```py\nprint(1)\n```\n"
    )
    spoken = speech_text(reply)
    assert spoken == (
        "Weather. It's sunny, sir. High of 21. Low of 12. "
        "See the forecast. (the code is on screen)."
    )
    for symbol in ("#", "*", "`", "](", "http"):
        assert symbol not in spoken


# ---------------------------------------------------------------- recording


class _FakeStream:
    def __init__(self, frames):
        self.frames = iter(frames)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def read(self, chunk):
        return next(self.frames), False


_LOUD = struct.pack("1024h", *([1000] * 1024))
_QUIET = bytes(1024 * 2)


def _install_mic(monkeypatch, frames):
    sd = SimpleNamespace(RawInputStream=lambda **kw: _FakeStream(frames))
    monkeypatch.setitem(sys.modules, "sounddevice", sd)


def _frame_count(wav: bytes) -> int:
    with wave.open(io.BytesIO(wav)) as wf:
        return wf.getnframes() // 1024


def test_record_utterance_returns_none_when_nobody_speaks(monkeypatch):
    _install_mic(monkeypatch, [_QUIET] * 10)
    assert record_utterance(sample_rate=1024, wait_seconds=3) is None


def test_record_utterance_drops_leading_silence(monkeypatch):
    frames = [_QUIET] * 8 + [_LOUD] * 2 + [_QUIET] * 5
    _install_mic(monkeypatch, frames)
    wav = record_utterance(
        sample_rate=1024, wait_seconds=20, silence_seconds=2, preroll_seconds=1
    )
    # one pre-roll chunk + two speech chunks + two trailing silence chunks
    assert _frame_count(wav) == 5


# ---------------------------------------------------------------- listen loop


@dataclass
class _Speech:
    wake_word: str = WAKE
    wake_ack: str = "Yes, sir?"
    follow_up_seconds: float = 6.0
    language: str = ""
    tts_backend: str = "kokoro"
    voice_id: str = ""
    voice_speed: float = 1.0


class _Console:
    def __init__(self):
        self.messages = []

    def print(self, message):
        self.messages.append(str(message))


class _STT:
    supports_hotwords = True

    def __init__(self, heard):
        self.heard = iter(heard)
        self.hotwords = []

    def transcribe(self, audio, **kwargs):
        self.hotwords.append(kwargs.get("hotwords"))
        return TranscriptionResult(text=next(self.heard))


def _session(monkeypatch, heard, utterances):
    session = VoiceSession(config=SimpleNamespace(speech=_Speech()))
    stt = _STT(heard)
    monkeypatch.setattr(session, "get_stt_backend", lambda: stt)
    queue = iter(utterances)
    monkeypatch.setattr(
        "openjarvis.speech.voice_io.record_utterance", lambda **kw: next(queue)
    )
    spoken = []
    monkeypatch.setattr(_voice_chat, "speak", lambda text, *a: spoken.append(text))
    return session, stt, spoken


def test_wake_and_command_in_one_breath(monkeypatch):
    session, stt, spoken = _session(
        monkeypatch,
        heard=["what's on TV", "Hey K, what's the time?"],
        utterances=[None, b"chatter", b"wake"],
    )
    assert read_wake_input(_Console(), session) == "what's the time?"
    assert spoken == []
    assert stt.hotwords[0] is None  # hint made Whisper drop the wake word


def test_wake_word_alone_is_acknowledged(monkeypatch):
    session, _, spoken = _session(
        monkeypatch,
        heard=["Hey K.", "Turn on the lights"],
        utterances=[b"wake", b"command"],
    )
    assert read_wake_input(_Console(), session) == "Turn on the lights"
    assert spoken == ["Yes, sir?"]


def test_follow_up_needs_no_wake_word(monkeypatch):
    session, _, _ = _session(
        monkeypatch, heard=["And tomorrow?"], utterances=[b"follow-up"]
    )
    session.awaiting_follow_up = True
    assert read_wake_input(_Console(), session) == "And tomorrow?"
    assert session.awaiting_follow_up is False


def test_dismissal_returns_to_waiting_for_wake_word(monkeypatch):
    session, _, _ = _session(
        monkeypatch,
        heard=["Thanks.", "Okay K, set a timer"],
        utterances=[b"thanks", b"wake"],
    )
    session.awaiting_follow_up = True
    assert read_wake_input(_Console(), session) == "set a timer"


def test_ctrl_c_exits(monkeypatch):
    session, _, _ = _session(monkeypatch, heard=[], utterances=[])

    def interrupted(**kw):
        raise KeyboardInterrupt

    monkeypatch.setattr("openjarvis.speech.voice_io.record_utterance", interrupted)
    assert read_wake_input(_Console(), session) is VOICE_EXIT


# ---------------------------------------------------------------- persona


def test_persona_written_when_missing_or_stock(tmp_path):
    soul = tmp_path / "SOUL.md"
    assert ensure_k_persona(soul) is True
    assert soul.read_text() == K_SOUL

    soul.write_text(
        "# Agent Persona\n\nYou are Jarvis, a helpful personal AI assistant.\n"
    )
    assert ensure_k_persona(soul) is True
    assert soul.read_text() == K_SOUL


def test_persona_keeps_user_edits(tmp_path):
    soul = tmp_path / "SOUL.md"
    soul.write_text("You are K but grumpier.")
    assert ensure_k_persona(soul) is False
    assert soul.read_text() == "You are K but grumpier."


# ---------------------------------------------------------------- local only


def test_local_only_tts_skips_cloud_backends(monkeypatch):
    from openjarvis.core.registry import TTSRegistry
    from openjarvis.speech import _tts_discovery

    tried = []

    class _Fake:
        def __init__(self, key):
            self.key = key

        def health(self):
            tried.append(self.key)
            return self.key != "kokoro"  # kokoro "not installed"

    monkeypatch.setattr(TTSRegistry, "contains", lambda key: True)
    monkeypatch.setattr(TTSRegistry, "get", lambda key: lambda: _Fake(key))

    assert _tts_discovery.get_tts_backend("openai_tts", local_only=True) is None
    assert tried == ["kokoro"]
    assert _tts_discovery.get_tts_backend("openai_tts").key == "openai_tts"


def test_local_only_stt_uses_only_whisper(monkeypatch):
    from openjarvis.core.config import JarvisConfig
    from openjarvis.speech import _discovery

    created = []

    def fake_create(key, config):
        created.append(key)
        return None

    monkeypatch.setattr(_discovery, "_create_backend", fake_create)
    config = JarvisConfig()
    config.speech.backend = "openai"  # cloud backend named in config
    assert _discovery.get_speech_backend(config) is None
    assert created == ["faster-whisper"]


# ---------------------------------------------------------------- login agent


def test_login_agent_runs_k_hands_free_forever(tmp_path):
    from openjarvis.k.launch_agent import LABEL, build_plist

    plist = build_plist(python="/py", home=tmp_path)
    assert plist["Label"] == LABEL
    assert plist["ProgramArguments"] == ["/py", "-m", "openjarvis.k.cli"]
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] is True
    assert "/opt/homebrew/bin" in plist["EnvironmentVariables"]["PATH"]
    assert plist["StandardOutPath"].endswith("Library/Logs/K.log")


def test_default_voice_is_british_female():
    from openjarvis.core.config import SpeechConfig
    from openjarvis.speech._tts_discovery import default_voice_for

    assert SpeechConfig().voice_id == "bf_emma"
    assert default_voice_for("kokoro") == "bf_emma"


def test_persona_upgrades_previous_k_version(tmp_path):
    from openjarvis.k.persona import _K_SOUL_V1

    soul = tmp_path / "SOUL.md"
    soul.write_text(_K_SOUL_V1)
    assert ensure_k_persona(soul) is True
    assert soul.read_text() == K_SOUL


def test_speech_text_never_reads_reasoning_aloud():
    assert speech_text("<think>The user wants Paris.</think>Paris, sir.") == (
        "Paris, sir."
    )
    assert speech_text("Okay, the user is asking...\n</think>\n\nParis.") == "Paris."


def test_login_agent_uses_small_context(tmp_path, monkeypatch):
    from openjarvis.k.launch_agent import build_plist

    monkeypatch.delenv("JARVIS_NUM_CTX", raising=False)
    assert build_plist(home=tmp_path)["EnvironmentVariables"]["JARVIS_NUM_CTX"] == (
        "4096"
    )


def test_persona_upgrades_v2(tmp_path):
    from openjarvis.k.persona import _K_SOUL_V2

    soul = tmp_path / "SOUL.md"
    soul.write_text(_K_SOUL_V2)
    assert ensure_k_persona(soul) is True
    assert soul.read_text() == K_SOUL


@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        ("what time is it?", "It's 4:05 PM."),
        ("What's the time", "It's 4:05 PM."),
        ("Can you tell me what time it is", None),
        ("what day is it today?", "It's Saturday, 28 November."),
        ("What's the date?", "It's Saturday, 28 November."),
        ("what time is my meeting", None),
    ],
)
def test_quick_answers_skip_the_model(asked, answer):
    from datetime import datetime

    from openjarvis.k.quick import quick_answer

    assert quick_answer(asked, now=lambda: datetime(2026, 11, 28, 16, 5)) == answer


def test_spoken_summary_caps_rambling():
    from openjarvis.cli._voice_chat import spoken_summary

    assert spoken_summary("Tokyo, sir.") == "Tokyo, sir."
    long = "Actually it's complicated. Tokyo is the capital. Kyoto was. Also Nara."
    assert spoken_summary(long) == (
        "Actually it's complicated. Tokyo is the capital. The rest is on screen."
    )


def _default_wake():
    from openjarvis.core.config import SpeechConfig

    return SpeechConfig().wake_word


@pytest.mark.parametrize(
    ("heard", "phrase", "command"),
    [
        ("Hello K, what's the weather?", "hello k", "what's the weather?"),
        ("Good morning, K.", "good morning k", ""),
        ("Morning K", "morning k", ""),
        ("Hi, Kay.", "hi k", ""),
        ("Yo K, play music", "yo k", "play music"),
        ("Good evening K", "good evening k", ""),
    ],
)
def test_greetings_wake_k(heard, phrase, command):
    match = match_wake_phrase(heard, _default_wake())
    assert match is not None
    assert (match.phrase, match.command) == (phrase, command)


@pytest.mark.parametrize("heard", ["Hello there", "Good morning everyone", "Hi."])
def test_greetings_without_k_do_not_wake(heard):
    assert match_wake_phrase(heard, _default_wake()) is None


def test_greeting_replies_are_time_aware():
    from datetime import datetime

    from openjarvis.k.quick import greeting_reply

    nine_am = lambda: datetime(2026, 11, 28, 9, 0)  # noqa: E731
    nine_pm = lambda: datetime(2026, 11, 28, 21, 0)  # noqa: E731
    assert greeting_reply("good morning k", nine_am) == (
        "Good morning, sir. What can I do for you?"
    )
    assert "Good evening" in greeting_reply("good morning k", nine_pm)
    assert "optimism" in greeting_reply("good morning k", nine_pm)
    assert greeting_reply("hello k", nine_am).startswith("Hello, sir")
    assert greeting_reply("hey k", nine_am) is None


def test_greeting_alone_is_greeted_back(monkeypatch):
    session, _, spoken = _session(
        monkeypatch,
        heard=["Hello K.", "What's on today?"],
        utterances=[b"hello", b"command"],
    )
    session._config.speech.wake_word = _default_wake()
    assert read_wake_input(_Console(), session) == "What's on today?"
    assert spoken[0].startswith(("Hello, sir", "Good"))


@pytest.mark.parametrize(
    ("heard", "command"),
    [("K.", ""), ("Kay?", ""), ("K, what time is it?", "what time is it?")],
)
def test_bare_k_wakes_at_the_start(heard, command):
    match = match_wake_phrase(heard, _default_wake())
    assert match is not None and match.command == command


@pytest.mark.parametrize(
    "heard",
    ["Kay said she'd call", "Okay.", "OK, let's go", "So K."],
)
def test_bare_k_does_not_misfire(heard):
    assert match_wake_phrase(heard, _default_wake()) is None


def test_thinking_ack_is_spoken_and_varies(monkeypatch):
    from openjarvis.cli._voice_chat import THINKING_ACKS, acknowledge_in_background

    session = VoiceSession(config=SimpleNamespace(speech=_Speech()))
    spoken = []
    monkeypatch.setattr(_voice_chat, "speak", lambda text, *a: spoken.append(text))
    for _ in range(6):
        acknowledge_in_background(_Console(), session).join()
    assert all(line in THINKING_ACKS for line in spoken)
    assert all(a != b for a, b in zip(spoken, spoken[1:]))


def test_persona_upgrades_v3(tmp_path):
    from openjarvis.k.persona import _K_SOUL_V3

    soul = tmp_path / "SOUL.md"
    soul.write_text(_K_SOUL_V3)
    assert ensure_k_persona(soul) is True
    assert soul.read_text() == K_SOUL
    assert "proactive" in K_SOUL


def test_persona_upgrades_v4_and_has_no_copyable_facts(tmp_path):
    from openjarvis.k.persona import _K_SOUL_V4

    soul = tmp_path / "SOUL.md"
    soul.write_text(_K_SOUL_V4)
    assert ensure_k_persona(soul) is True
    # Small models copy examples word for word; none may contain a fake fact.
    for invented in ("Odette", "Rain from noon", "Done."):
        assert invented not in K_SOUL


def test_k_turns_memory_on_once_and_respects_user_choice(tmp_path):
    import tomllib

    from openjarvis.k.defaults import ensure_k_defaults

    cfg = tmp_path / "config.toml"
    cfg.write_text('[engine]\ndefault = "ollama"\n')
    assert ensure_k_defaults(cfg) == ["memory.enabled"]
    assert tomllib.loads(cfg.read_text())["memory"]["enabled"] is True
    assert ensure_k_defaults(cfg) == []  # idempotent

    off = tmp_path / "off.toml"
    off.write_text("[memory]\nenabled = false\n")
    assert ensure_k_defaults(off) == []
    assert "true" not in off.read_text()
