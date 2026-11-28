#!/bin/bash
# One-time: create run/memory from the seed (never overwrites existing notes).
cd "$(dirname "$0")"
mkdir -p memory
for f in memory-seed/*.md; do [ -e "memory/$(basename "$f")" ] || cp "$f" "memory/"; done
echo "K's run folder is ready: cd $(pwd) && claude"
