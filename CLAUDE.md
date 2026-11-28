# K (fork of OpenJarvis)

K is Owen's personal, voice-first assistant, inspired by Jarvis. She is a
generalist, runs locally first, and can use Owen's Mac and accounts to do
tasks and report back. This repo is a fork of OpenJarvis (see
`docs/k/` and the provenance doc); K's own code lives in `src/openjarvis/k/`
and is wired in through small hooks in `src/openjarvis/cli/chat_cmd.py`.
Keep upstream code untouched where a K hook will do.

## How K runs on Owen's Mac (M1 Air, 8 GB, bash Terminal)
- `k` (`openjarvis.k.cli`) = `jarvis chat --wake` plus K's persona/defaults.
  A launchd agent (`k agent install`, label `ai.k.assistant`) keeps it
  listening for "Hey K" at login; log: `~/Library/Logs/K.log`.
- Config and data: `~/.openjarvis/` (`config.toml`, `connectors/*.json`
  credentials at 0600, `k/state.json`, `k/whatsapp/`). K settings are `[k]`
  in `config.toml` (`location`, `lookups`, `messaging`, `self_report`).
- Model: local Llama 3.2 3B via Ollama, 4k context (memory is tight).
  Voice: local Whisper "base" for speech-to-text, Kokoro British female TTS.
- Order of routing: instant rules (`k/quick.py`, `k/messaging.py`,
  `k/lookup.py`) -> local Llama -> Claude (Haiku/Sonnet, Opus only for the
  heaviest) via Claude Code on Owen's Mac with his Claude Pro plan. Never a
  paid API key. K says out loud when she uses Claude.
- Default "near me" location: Bandung, Indonesia.
- Messaging: Gmail by app password (read-only IMAP, `k/mail.py`), WhatsApp via
  a linked-device Baileys bridge run by a second launchd agent
  (`ai.k.whatsapp`, `k/whatsapp.py`). See `docs/k/MESSAGING.md`. Owen uses
  WhatsApp, not iMessage; iMessage is optional and low priority.

## Rules for working on K
- Be credit-efficient: use Sonnet; Opus only for tricky bugs. Batch questions
  to Owen. One live test on the Mac per feature, not per tweak. Re-run only
  failing tests. Keep the Mac install in sync with the branch under test.
- Tests: `PYTHONPATH=src python -m pytest tests/k`. Add tests for any new
  K behaviour. Keep memory use low (no new always-on heavy processes).
- Local and free by default. No paid APIs, no new cloud accounts without
  Owen agreeing.

## Safety rules (do not weaken)
- K's Terminal/shell command tool stays OFF.
- Sending anything on Owen's behalf (email, WhatsApp, anything outward-facing)
  requires Owen's spoken yes right after K reads it back. Reading is
  read-only: never mark mail read, move or delete anything.
- K must never claim to have done something she didn't. Report what the
  connector confirmed; say "can't confirm" otherwise. Say plainly when
  something isn't connected.
- Never put passwords or tokens in the repo, logs or chat; Owen types
  credentials into Terminal himself.
- Ask Owen before each new permission (Google, macOS privacy, WhatsApp link)
  and walk him through it step by step.

## Personality
Bold, cheeky Jarvis wit ("Going on a date tonight, sir, I presume?"), British
female voice, short spoken answers, proactive offers of a next step.
