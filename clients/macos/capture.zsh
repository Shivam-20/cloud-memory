#!/bin/zsh
# Shortcuts > Run Shell Script > Pass Input to stdin. No clipboard access.
set -eu
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export MEMORY_CAPTURE_URL="$(/bin/cat "$HOME/.config/memory/capture-origin")"
export MEMORY_CAPTURE_TOKEN="$(/usr/bin/security find-generic-password -a "$USER" -s cloud-memory-capture -w)"
exec memory capture --stdin
