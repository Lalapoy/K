"""Voice input/output helpers for the interactive chat session."""

from __future__ import annotations

import logging
import queue
import re
import threading
from typing import Any, Optional

from rich.markup import escape

logger = logging.getLogger(__name__)

VOICE_EXIT = object()

# Replies are spoken sentence by sentence so playback can start after the
# first chunk is synthesized instead of after the whole reply. Fragments
# shorter than this are merged into the next one ("Sim, senhor." alone would
# add a pause for little gain).
_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+")
_MIN_SPEECH_CHUNK_CHARS = 20

# Only local backends are warmed up with a real synthesis: for API backends
# it would be a billed request the user never asked for.
_LOCAL_TTS_BACKENDS = frozenset({"kokoro"})

# Backend selection is shared with the API server and lives in
# openjarvis.speech._tts_discovery. Importing that at module level would pull
# the whole speech stack -- numpy included -- into every `jarvis` invocation,
# which tests/cli/test_cli.py guards against, so these aliases resolve lazily.
_LAZY_TTS_NAMES = {
    "_TTS_BACKEND_ORDER": "TTS_BACKEND_ORDER",
    "_BACKEND_DEFAULT_VOICE": "BACKEND_DEFAULT_VOICE",
}


def __getattr__(name: str) -> Any:
    target = _LAZY_TTS_NAMES.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from openjarvis.speech import _tts_discovery

    return getattr(_tts_discovery, target)


def _terminal_safe_text(value: object) -> str:
    """Remove terminal controls and escape Rich markup from dynamic text."""
    printable = "".join(
        char for char in str(value) if char in ("\n", "\t") or char.isprintable()
    )
    return escape(printable)


class VoiceSession:
    """Cache healthy speech backends for one interactive chat session."""

    def __init__(self, config: object | None = None) -> None:
        self._config = config
        self._stt_resolved = False
        self._stt_backend: Any = None
        self._tts_backend: Any = None
        self._tts_attempted: set[str] = set()
        self._voice_prefs: tuple[str, str, float] | None = None
        self._voice_warned: set[str] = set()
        # Held while a backend is resolved or warmed up, so a turn that starts
        # mid warm-up waits for the loaded model instead of loading a second copy.
        self._stt_lock = threading.RLock()
        self._tts_lock = threading.RLock()
        self._synthesis_lock = threading.Lock()
        # Hands-free mode: set after K speaks a reply, so the next listen
        # accepts a follow-up without the wake word.
        self.awaiting_follow_up = False
        self._wake_announced = False
        self._last_ack = ""

    def _synthesize(
        self,
        backend: Any,
        text: str,
        synth_kwargs: dict[str, Any],
        *,
        cancel_event: threading.Event | None = None,
    ) -> Any:
        """Serialize generation across replies and cancel work waiting for a slot."""
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Speech synthesis cancelled")
            if self._synthesis_lock.acquire(timeout=0.05):
                break
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Speech synthesis cancelled")
            return backend.synthesize(text, **synth_kwargs)
        finally:
            self._synthesis_lock.release()

    def warm_up(self) -> None:
        """Load the STT and TTS models in a background thread.

        Both load lazily on first use, which on CPU adds tens of seconds to
        the first voice turn. Failures are only logged here; the real call
        reports them to the user.
        """
        threading.Thread(target=self._warm_up, name="voice-warmup", daemon=True).start()

    def _warm_up(self) -> None:
        with self._stt_lock:
            try:
                ensure_model = getattr(self.get_stt_backend(), "_ensure_model", None)
                if callable(ensure_model):
                    ensure_model()
            except Exception:
                logger.debug("STT warm-up failed", exc_info=True)
        with self._tts_lock:
            try:
                backend = self.get_tts_backend()
                if getattr(backend, "backend_id", "") in _LOCAL_TTS_BACKENDS:
                    # A short synthesis also loads the language pipeline and
                    # voice tensor, not just the shared model.
                    self._synthesize(backend, "Ok.", self.synth_kwargs_for(backend))
            except Exception:
                logger.debug("TTS warm-up failed", exc_info=True)

    def get_stt_backend(self) -> Any:
        """Resolve and health-check STT once, then reuse the loaded backend."""
        with self._stt_lock:
            if not self._stt_resolved:
                from openjarvis.core.config import load_config
                from openjarvis.speech._discovery import get_speech_backend

                config = self._config if self._config is not None else load_config()
                self._stt_backend = get_speech_backend(config)
                self._stt_resolved = True
            return self._stt_backend

    def get_stt_language(self) -> Optional[str]:
        """Return the configured ``speech.language``, or None to auto-detect."""
        from openjarvis.core.config import load_config

        config = self._config if self._config is not None else load_config()
        return (getattr(config.speech, "language", "") or "").strip() or None

    def _local_only(self) -> bool:
        from openjarvis.core.config import load_config

        config = self._config if self._config is not None else load_config()
        return bool(getattr(getattr(config, "engine", None), "local_only", False))

    def get_wake_settings(self) -> tuple[str, str, float]:
        """Return configured ``(wake_word, wake_ack, follow_up_seconds)``."""
        from openjarvis.core.config import load_config

        config = self._config if self._config is not None else load_config()
        speech = getattr(config, "speech", None)
        return (
            getattr(speech, "wake_word", "") or "Hey K",
            getattr(speech, "wake_ack", "") or "",
            float(getattr(speech, "follow_up_seconds", 6.0) or 0.0),
        )

    def get_tts_backend(self) -> Any:
        """Return a cached healthy TTS backend, falling through once per key."""
        with self._tts_lock:
            if self._tts_backend is not None:
                return self._tts_backend

            from openjarvis.speech._tts_discovery import get_tts_backend

            preferred, _, _ = self.get_voice_preferences()
            self._tts_backend = get_tts_backend(
                preferred,
                attempted=self._tts_attempted,
                local_only=self._local_only(),
            )
            return self._tts_backend

    def synth_kwargs_for(self, backend: Any, console: Any = None) -> dict[str, Any]:
        """Keyword arguments for ``backend.synthesize`` from the voice config."""
        voice_id, speed = self.voice_for_backend(backend, console)
        synth_kwargs: dict[str, Any] = {"output_format": "wav", "speed": speed}
        if voice_id:
            synth_kwargs["voice_id"] = voice_id
        return synth_kwargs

    def get_voice_preferences(self) -> tuple[str, str, float]:
        """Resolve configured (tts_backend, voice_id, speed), cached per session."""
        if self._voice_prefs is None:
            from openjarvis.core.config import load_config
            from openjarvis.speech._tts_discovery import voice_preferences

            config = self._config if self._config is not None else load_config()
            self._voice_prefs = voice_preferences(config)
        return self._voice_prefs

    def voice_for_backend(self, backend: Any, console: Any = None) -> tuple[str, float]:
        """Return the voice ID valid for ``backend``, plus the configured speed.

        Voice IDs are not portable across backends, so the configured
        ``speech.voice_id`` is honored only when ``backend`` is the configured
        ``speech.tts_backend``. Otherwise the fallback backend's own default is
        used and the substitution is reported once per session.
        """
        want_backend, voice_id, speed = self.get_voice_preferences()
        active = getattr(backend, "backend_id", "") or ""
        if active == want_backend:
            return voice_id, speed

        from openjarvis.speech._tts_discovery import default_voice_for

        substitute = default_voice_for(active)
        if console is not None and active not in self._voice_warned:
            self._voice_warned.add(active)
            console.print(
                f"[dim yellow]Voice: {want_backend!r} unavailable — using "
                f"{active!r} with its default voice "
                f"({substitute or 'backend default'}).[/dim yellow]"
            )
        return substitute, speed

    def discard_tts_backend(self) -> None:
        """Forget a backend that failed synthesis and allow the next fallback."""
        self._tts_backend = None


def read_voice_input(console: Any, session: VoiceSession) -> Optional[str] | object:
    """Accept a typed command/message, or record after an empty submission."""
    try:
        typed = input("You> [type, or press Enter to speak] ")
    except (EOFError, KeyboardInterrupt):
        return VOICE_EXIT
    typed = typed.strip()
    return typed if typed else record_voice(console, session)


def record_voice(
    console: Any,
    session: VoiceSession | None = None,
) -> Optional[str] | object:
    """Record from mic, transcribe, and return text or a loop sentinel."""
    from openjarvis.speech.voice_io import record_until_silence

    active_session = session or VoiceSession()
    backend = active_session.get_stt_backend()
    if backend is None:
        console.print(
            "[red]No speech-to-text backend available. "
            "Install the voice dependencies with: "
            "pip install 'OpenJarvis[speech]', or configure a healthy "
            "OpenAI/Deepgram backend.[/red]"
        )
        return VOICE_EXIT

    console.print("[dim cyan]Listening… (speak now, stops on silence)[/dim cyan]")
    try:
        audio_bytes = record_until_silence()
    except KeyboardInterrupt:
        return VOICE_EXIT
    except Exception as exc:
        # PortAudio failures are regular Exceptions (and can surface as
        # OSError), so report them without letting terminal control sequences
        # through. SystemExit deliberately continues to propagate, while
        # Ctrl-C maps to the chat loop's graceful-exit sentinel above.
        console.print(f"[red]Mic error: {_terminal_safe_text(exc)}[/red]")
        return VOICE_EXIT

    console.print("[dim]Transcribing…[/dim]")
    try:
        result = backend.transcribe(
            audio_bytes, format="wav", language=active_session.get_stt_language()
        )
        text = result.text.strip()
        if text:
            console.print(f"[bold]You (voice):[/bold] {_terminal_safe_text(text)}")
            return text
        console.print("[dim]Nothing heard — try again.[/dim]")
        return None
    except Exception as exc:
        console.print(f"[red]Transcription error: {_terminal_safe_text(exc)}[/red]")
        return None


def speak(text: str, console: Any, session: VoiceSession | None = None) -> None:
    """Synthesize and play text, reusing a healthy backend for the session."""
    from openjarvis.k import screen as k_screen

    k_screen.state_event("speaking")
    try:
        _speak(text, console, session)
    finally:
        k_screen.state_event("idle")


def _speak(text: str, console: Any, session: VoiceSession | None = None) -> None:
    from openjarvis.speech.voice_io import play_wav

    active_session = session or VoiceSession()

    # Resolved before the loop: a bad config value must surface as a config
    # error, not be swallowed by the per-backend fallback handler below.
    try:
        active_session.get_voice_preferences()
    except Exception as exc:
        console.print(f"[red]Invalid speech config: {_terminal_safe_text(exc)}[/red]")
        return

    spoken = speech_text(text)
    if not spoken:
        return
    chunks = _split_for_speech(spoken)
    while (backend := active_session.get_tts_backend()) is not None:
        try:
            synth_kwargs = active_session.synth_kwargs_for(backend, console)
            # Only the first chunk decides whether this backend works; once it
            # is playing, falling back would restart the reply from the top.
            first = active_session._synthesize(backend, chunks[0], synth_kwargs)
        except Exception as exc:
            console.print(
                f"[dim yellow]Voice backend "
                f"{getattr(backend, 'backend_id', '?')!r} failed: "
                f"{_terminal_safe_text(exc)}[/dim yellow]"
            )
            active_session.discard_tts_backend()
            continue
        _play_pipelined(
            backend, first, chunks[1:], synth_kwargs, console, play_wav, active_session
        )
        return

    console.print(
        "[dim yellow]No TTS backend available — install kokoro: "
        "pip install kokoro[/dim yellow]"
    )


_THINK_BLOCK = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL | re.IGNORECASE)
_CODE_BLOCK = re.compile(r"```.*?(?:```|$)", re.DOTALL)
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_BARE_URL = re.compile(r"https?://\S+")
_MD_LINE_PREFIX = re.compile(r"^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)", re.M)
_MD_EMPHASIS = re.compile(r"(\*\*|__|\*|_|~~|`)(?=\S)(.+?)(?<=\S)\1")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}.*$", re.M)


def speech_text(text: str) -> str:
    """Turn a Markdown reply into text that sounds right read aloud.

    Code blocks and URLs stay on screen only; headings, bullets, emphasis and
    table pipes are dropped so the voice does not read out symbols.
    """
    # Reasoning models (e.g. qwen3) may emit <think>...</think>, sometimes
    # with the opening tag missing; never read the reasoning aloud.
    text = _THINK_BLOCK.sub(" ", text)
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    out = _CODE_BLOCK.sub(" (the code is on screen) ", text)
    out = _MD_LINK.sub(r"\1", out)
    out = _BARE_URL.sub("the link on screen", out)
    out = _TABLE_RULE.sub("", out)
    out = _MD_LINE_PREFIX.sub("", out)
    out = _MD_EMPHASIS.sub(r"\2", out)
    out = out.replace("`", "").replace("|", ", ")
    # Line breaks between list items become sentence breaks for pacing.
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    joined = " ".join(line if line[-1] in ".!?:;,…" else f"{line}." for line in lines)
    return re.sub(r"\s+", " ", joined).strip()


# Said while the model works on a request, so the user knows they were heard.
# Short, in character, and varied; never the same line twice in a row.
THINKING_ACKS = (
    "One moment, sir.",
    "Let me look into that.",
    "On it.",
    "Give me a second.",
    "Right away, sir.",
    "Let me think.",
    "Working on it.",
)


def pick_thinking_ack(previous: str = "") -> str:
    import random

    return random.choice([a for a in THINKING_ACKS if a != previous])


def acknowledge_in_background(console: Any, session: VoiceSession) -> threading.Thread:
    """Speak a short acknowledgement on a background thread and return it.

    The caller joins the thread before speaking the real reply so the two
    never overlap.
    """
    line = pick_thinking_ack(getattr(session, "_last_ack", ""))
    session._last_ack = line
    thread = threading.Thread(
        target=speak, args=(line, console, session), name="voice-ack", daemon=True
    )
    thread.start()
    return thread


def spoken_summary(text: str, max_sentences: int = 2) -> str:
    """The first ``max_sentences`` of a reply, noting when the rest is on screen."""
    sentences = [s for s in _SENTENCE_BREAK.split(speech_text(text)) if s]
    if len(sentences) <= max_sentences:
        return " ".join(sentences)
    return " ".join(sentences[:max_sentences]) + " The rest is on screen."


def _split_for_speech(text: str) -> list[str]:
    """Split a reply into sentence-sized chunks for incremental playback."""
    chunks: list[str] = []
    pending = ""
    for sentence in _SENTENCE_BREAK.split(text.strip()):
        pending = f"{pending} {sentence}".strip()
        if len(pending) >= _MIN_SPEECH_CHUNK_CHARS:
            chunks.append(pending)
            pending = ""
    if pending:
        chunks.append(pending)
    return chunks or [text]


def _play_pipelined(
    backend: Any,
    first: Any,
    rest: list[str],
    synth_kwargs: dict[str, Any],
    console: Any,
    play_wav: Any,
    session: VoiceSession,
) -> None:
    """Play ``first`` while prefetching at most one subsequent chunk.

    Cancellation prevents further synthesis. An already-running synchronous
    backend call may finish, so joining it on interruption is time-bounded.
    """
    results: queue.Queue[Any] = queue.Queue(maxsize=1)
    stop = threading.Event()
    finished = threading.Event()
    slots = threading.Semaphore(1)

    def synthesize_rest() -> None:
        try:
            for chunk in rest:
                while not stop.is_set():
                    if slots.acquire(timeout=0.05):
                        break
                else:
                    return
                if stop.is_set():
                    return
                try:
                    result = session._synthesize(
                        backend, chunk, synth_kwargs, cancel_event=stop
                    )
                except Exception as exc:
                    if not stop.is_set():
                        results.put(exc)
                    return
                if stop.is_set():
                    return
                # A slot is released only when the player consumes a result.
                results.put(result)
        finally:
            finished.set()

    producer = None
    if rest:
        producer = threading.Thread(
            target=synthesize_rest, name="voice-tts", daemon=True
        )
        producer.start()

    try:
        result = first
        for remaining in range(len(rest), -1, -1):
            if isinstance(result, Exception):
                console.print(
                    f"[dim yellow]Voice playback stopped: "
                    f"{_terminal_safe_text(result)}[/dim yellow]"
                )
                return
            if result.audio:
                play_wav(result.audio, sample_rate=result.sample_rate)
            if remaining:
                while True:
                    try:
                        result = results.get(timeout=0.05)
                    except queue.Empty:
                        if finished.is_set() and results.empty():
                            raise RuntimeError(
                                "Speech synthesis ended before the next audio chunk"
                            ) from None
                    else:
                        slots.release()
                        break
    except Exception as exc:
        console.print(
            "[dim yellow]Voice playback failed: "
            f"{_terminal_safe_text(exc)}[/dim yellow]"
        )
    finally:
        stop.set()
        slots.release()
        if producer is not None:
            producer.join(timeout=0.25)


# Saying one of these after a reply ends the follow-up and K goes back to
# waiting for its wake word.
_DISMISSALS = frozenset(
    {
        "thanks",
        "thank you",
        "thanks k",
        "thank you k",
        "that's all",
        "that's it",
        "never mind",
        "nevermind",
        "no",
        "nope",
        "stop",
        "cancel",
    }
)


def _normalized(text: str) -> str:
    return re.sub(r"[^a-z' ]+", "", text.lower()).strip()


def _transcribe(console: Any, session: VoiceSession, audio: bytes) -> str:
    backend = session.get_stt_backend()
    kwargs: dict[str, Any] = {"format": "wav", "language": session.get_stt_language()}
    # No ``hotwords`` hint: on a real M1 it made Whisper drop "Hey K" from
    # the transcript (base and tiny), while unhinted spellings such as
    # "Hey Kay" are already covered by the wake-word matcher.
    try:
        return backend.transcribe(audio, **kwargs).text.strip()
    except Exception as exc:
        console.print(f"[red]Transcription error: {_terminal_safe_text(exc)}[/red]")
        return ""


def read_wake_input(console: Any, session: VoiceSession) -> Optional[str] | object:
    """Hands-free input: wait for the wake word, then return the spoken command.

    Returns the command text, ``None`` when nothing usable was heard (the chat
    loop just calls again), or ``VOICE_EXIT`` on Ctrl-C. "Hey K, <command>"
    in one breath returns the command straight away; "Hey K" alone is answered
    with the configured acknowledgement and the next utterance is the command.
    """
    from openjarvis.speech.voice_io import record_utterance
    from openjarvis.speech.wake_word import is_meaningful_command, match_wake_phrase

    if session.get_stt_backend() is None:
        console.print(
            "[red]No speech-to-text backend available. "
            "Install the voice dependencies with: "
            "pip install 'OpenJarvis[speech]'.[/red]"
        )
        return VOICE_EXIT

    wake_word, wake_ack, follow_up_seconds = session.get_wake_settings()
    first_phrase = wake_word.split(",")[0].strip()

    try:
        if session.awaiting_follow_up:
            session.awaiting_follow_up = False
            if follow_up_seconds > 0:
                console.print("[dim cyan]Listening for a follow-up…[/dim cyan]")
                from openjarvis.k import screen as k_screen

                k_screen.state_event("listening")
                audio = record_utterance(wait_seconds=follow_up_seconds)
                if audio is not None:
                    text = _transcribe(console, session, audio)
                    match = match_wake_phrase(text, wake_word)
                    if match is not None:
                        text = match.command
                    if text and _normalized(text) not in _DISMISSALS:
                        if is_meaningful_command(text):
                            console.print(
                                f"[bold]You (voice):[/bold] {_terminal_safe_text(text)}"
                            )
                            return text
                    session._wake_announced = False

        if not session._wake_announced:
            console.print(
                f"[dim cyan]Waiting for “{_terminal_safe_text(first_phrase)}”… "
                "(Ctrl-C to quit)[/dim cyan]"
            )
            session._wake_announced = True

        while True:
            # A longer end-of-speech pause than for commands, so the natural
            # pause in "Good morning K, what time is it?" doesn't cut the
            # question off (the mic is closed while transcribing).
            audio = record_utterance(wait_seconds=10.0, silence_seconds=1.3)
            if audio is None:
                continue
            text = _transcribe(console, session, audio)
            match = match_wake_phrase(text, wake_word)
            if match is None:
                logger.debug("Ignored speech without wake word: %r", text)
                continue
            session._wake_announced = False
            if is_meaningful_command(match.command):
                console.print(
                    f"[bold]You (voice):[/bold] {_terminal_safe_text(match.command)}"
                )
                return match.command
            break

        # Wake word on its own: acknowledge (greet back if it was a
        # greeting), then take the command.
        from openjarvis.k.quick import greeting_reply

        reply = greeting_reply(match.phrase) or wake_ack
        if reply:
            speak(reply, console, session)
        console.print("[dim cyan]Listening…[/dim cyan]")
        from openjarvis.k import screen as k_screen

        k_screen.state_event("listening")
        audio = record_utterance(wait_seconds=6.0, max_seconds=30.0)
        if audio is None:
            console.print("[dim]Nothing heard.[/dim]")
            return None
        text = _transcribe(console, session, audio)
        if not is_meaningful_command(text):
            console.print("[dim]Nothing heard.[/dim]")
            return None
        console.print(f"[bold]You (voice):[/bold] {_terminal_safe_text(text)}")
        return text
    except KeyboardInterrupt:
        return VOICE_EXIT
    except Exception as exc:
        console.print(f"[red]Mic error: {_terminal_safe_text(exc)}[/red]")
        return VOICE_EXIT


__all__ = [
    "VOICE_EXIT",
    "VoiceSession",
    "read_voice_input",
    "read_wake_input",
    "record_voice",
    "speak",
    "THINKING_ACKS",
    "acknowledge_in_background",
    "speech_text",
    "spoken_summary",
]
