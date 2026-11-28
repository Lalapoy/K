# K asks Claude when Llama isn't enough

K answers quick things herself and hands hard questions to Claude through
Claude Code (`claude -p`) on the Mac, signed in with Owen's Claude plan.
It never uses a paid API key (`ANTHROPIC_API_KEY` is removed from the call).

## Setup (once)
1. `curl -fsSL https://claude.ai/install.sh | bash`
2. Run `claude` and choose the **Claude subscription** login.
3. Check: `claude -p "hi" --model haiku`

## Routing (`k/router.py`)
1. Instant rules: clock, messaging, map lookups (no model).
2. Local Llama 3.2 3B: chit-chat, greetings, short simple talk.
3. Haiku: factual questions. 4. Sonnet: summaries, drafts, code, multi-part.
5. Opus: reports, documents, long research (rare).

The choice is a local keyword check (no model call). Also, if Llama hedges
("I'm not sure", "as an AI") on a real question, K asks Haiku once.

K says the hand-off aloud ("Let me ask my cleverer cousin, sir."), speaks at
most two sentences, and prints the full answer. Every call is logged in
`~/.openjarvis/k/claude_log.jsonl` (the future screen can read it).

Failures (not installed, signed out, limit reached, timeout) are reported
honestly and Llama answers instead. After a limit or sign-in failure K stops
trying Claude for 30/10 minutes.

## Settings (`[k]` in config.toml)
`claude = true`, `claude_path = ""`, `claude_max_model = "opus"`
(set `"sonnet"` or `"haiku"` to cap cost; `claude = false` = fully local).

## Approximate cost in your Claude limits
Calls have no tools and tiny prompts, so a Haiku answer costs about as much as
a short chat message, Sonnet a few times more, Opus several times more again.
Estimate only: check the log's `cost_usd` and your usage page.
