# K, run side
Day-to-day K: Claude Code started in this folder becomes K (persona in
`CLAUDE.md`, memory in `memory/`, tools in `tools/`). The build side is the
repo one level up.

    cd ~/K/run && ./setup.sh   # first time only
    claude                      # talk to K (type, or dictate with macOS Dictation / Claude voice)

Hands-free "Hey K" uses the same folder: the listener starts Claude here, so
persona, memory and tools apply there too, spoken in the British Kokoro voice.

## K's screen
`k screen` opens a small local page (127.0.0.1:8765) with an orb that shows
what K is doing, the full conversation, a type/talk box, and cards for tables,
charts, weather, WhatsApp and email. The "Hey K" listener feeds it live.
