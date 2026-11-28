# Talking to K

K listens for **"Hey K"** (or just "K", "Okay K", "Hi K", "Hello K", "Good morning K" and similar greetings), does what you ask, and answers out
loud in a British female voice. Everything runs on your Mac: speech-to-text is
faster-whisper, the voice is Kokoro (`bf_emma`), and the brain is whatever
model OpenJarvis is set up with (Ollama by default).

## Free by default: local only

K ships with `[engine] local_only = true`. It never calls a cloud model or a
cloud speech service, even if API keys are set: the brain is a local Ollama
model, hearing is faster-whisper and the voice is Kokoro, so it costs nothing
to run. A good starting model on an Apple Silicon Mac is `qwen3:8b`
(`ollama pull qwen3:8b`); on an 8 GB Mac use `llama3.2:3b` (fast, about 2 GB) or `qwen3:4b-instruct`, which answers
directly instead of thinking out loud.

To allow cloud models or voices later, add this to `~/.openjarvis/config.toml`:

```toml
[engine]
local_only = false
```

## One-time setup (Mac)

```bash
brew install espeak-ng                    # Kokoro pronunciation for unusual words
cd ~/path/to/K
uv sync --extra speech --extra voice      # or: pip install -e '.[speech,voice]'
brew install ollama && ollama pull qwen3:8b  # free local brain
jarvis init                               # pick that model if you haven't yet
```

The first run downloads the Whisper and Kokoro models (a few hundred MB). macOS
will ask Terminal for microphone access the first time: allow it.

## Use it

```bash
k
```

- Say **"Hey K, what's the weather tomorrow?"** in one go, or say **"Hey K"**,
  wait for "Yes, sir?", then ask.
- After K answers, the mic stays open for a few seconds, so a follow-up such
  as "and on Sunday?" needs no wake word. Say "thanks" or just stay quiet and
  K goes back to waiting for "Hey K".
- `Ctrl-C` quits.
- `k --no-wake` is push-to-talk instead: press Enter to speak, or type.
- Any `jarvis chat` option works, e.g. `k -m qwen3:8b`. `jarvis chat --wake`
  is the same thing without K's persona check.

## Always on: start K by voice alone

```bash
uv run k agent install     # listen for "Hey K" whenever you're logged in
uv run k agent status
uv run k agent uninstall   # stop it
```

This adds a macOS login agent that runs K in the background and restarts it if
it stops, so "Hey K" works without opening Terminal. Output goes to
`~/Library/Logs/K.log`. macOS asks for microphone access the first time.

The first time `k` runs it writes K's personality to `~/.openjarvis/SOUL.md`
(only if that file is missing or still the stock "You are Jarvis" text). Edit
that file to change how K talks; K will not overwrite your edits.

## Settings

In `~/.openjarvis/config.toml`:

```toml
[speech]
wake_word = "Hey K, Hello K, Good morning K"   # comma-separated; any phrase works
wake_ack = "Yes, sir?"        # said when you only say the wake word ("" for silence)
follow_up_seconds = 6.0       # 0 turns follow-ups off
model = "base"                # Whisper size; "small" is more accurate but slower
tts_backend = "kokoro"        # or openai_tts / cartesia / elevenlabs
voice_id = "bf_emma"          # Kokoro: bf_isabella, bf_alice, bm_george, ...
voice_speed = 1.0
```

## How the wake word works

K records each thing it hears, transcribes it locally, and only acts when the
transcript starts with a wake phrase. Whisper spells "K" several ways ("Kay",
"Hey, K."), so close spellings count too (see
`src/openjarvis/speech/wake_word.py`). Nothing is sent anywhere unless you
choose a cloud speech backend.

Trade-offs worth knowing: the mic only triggers on sound above a fixed
loudness, so a very noisy room means more transcription work, and a very quiet
voice may need you to lean in. If "Hey K" is missed or misfires often, a
dedicated wake-word model (openWakeWord) is the next step.

Reply text is cleaned before it is spoken: Markdown symbols are dropped and
code blocks or links are replaced with "on screen".

## Web search and nearby places

K answers these with free, keyless services before asking the model:

- "Restaurants near me", "find a pharmacy", "nearest MRT station",
  "good sushi in Tampines": OpenStreetMap (Nominatim + Overpass). A plain
  "what's nearby" is read straight from the map, closest first. "Best" or
  "good" also pulls web results, since the map has no reviews, and the model
  picks one to three in two sentences.
- "Search the web for ...", "look up ...", "latest news on ...": the built-in
  `web_search` tool (You.com's free keyless tier, falling back to DuckDuckGo).

Set where "near me" means in `~/.openjarvis/config.toml`:

```toml
[k]
location = "Tampines, Singapore"   # default "Singapore"
lookups = true                     # false turns live lookups off
```

The `nearby_places` tool is also available to tool-calling agents.
