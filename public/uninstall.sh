#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${HOME}/.local/share/clipboard-ai-assistant"
LOCK_FILE="/tmp/clipboard_ai_assistant.lock"

pkill -f "clipboard-ai-assistant/main.py" 2>/dev/null || true
sleep 0.2
rm -rf "$INSTALL_DIR" "$LOCK_FILE"

echo "Clipboard AI Assistant stopped and removed from ${INSTALL_DIR}."
