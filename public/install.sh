#!/usr/bin/env bash
set -euo pipefail

REPO_ZIP_URL="https://github.com/init-krish/clipboard-ai-assistant/archive/refs/heads/main.zip"
INSTALL_DIR="${HOME}/.local/share/clipboard-ai-assistant"
TMP_DIR="$(mktemp -d)"

cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

OS_NAME="$(uname -s)"
echo "Installing Clipboard AI Assistant for ${OS_NAME} into ${INSTALL_DIR}..."

# Check OS dependencies on Debian/Ubuntu Linux
if [ "$OS_NAME" = "Linux" ] && command -v apt-get >/dev/null 2>&1; then
  NEED_PKGS=()
  python3 -c "import tkinter" >/dev/null 2>&1 || NEED_PKGS+=("python3-tk")
  python3 -m venv --help >/dev/null 2>&1 || NEED_PKGS+=("python3-venv")
  command -v xclip >/dev/null 2>&1 || command -v xsel >/dev/null 2>&1 || command -v wl-paste >/dev/null 2>&1 || NEED_PKGS+=("xclip")
  command -v scrot >/dev/null 2>&1 || command -v gnome-screenshot >/dev/null 2>&1 || command -v grim >/dev/null 2>&1 || NEED_PKGS+=("scrot")
  command -v unzip >/dev/null 2>&1 || NEED_PKGS+=("unzip")

  if [ "${#NEED_PKGS[@]}" -gt 0 ]; then
    echo "Installing system packages: ${NEED_PKGS[*]}"
    if [ "$(id -u)" -eq 0 ]; then
      apt-get update -qq && apt-get install -y -qq "${NEED_PKGS[@]}"
    elif command -v sudo >/dev/null 2>&1; then
      sudo apt-get update -qq && sudo apt-get install -y -qq "${NEED_PKGS[@]}"
    else
      echo "Please install manually: ${NEED_PKGS[*]}"
    fi
  fi
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required. Please install Python 3.10+ and retry." >&2
  exit 1
fi

curl -fsSL "$REPO_ZIP_URL" -o "${TMP_DIR}/repo.zip"
python3 -m zipfile -e "${TMP_DIR}/repo.zip" "${TMP_DIR}/extracted"
EXTRACTED_ROOT="$(find "${TMP_DIR}/extracted" -mindepth 1 -maxdepth 1 -type d | head -n 1)"

mkdir -p "$INSTALL_DIR"
cp -f "${EXTRACTED_ROOT}/main.py" "${INSTALL_DIR}/main.py"
cp -f "${EXTRACTED_ROOT}/requirements.txt" "${INSTALL_DIR}/requirements.txt"
cp -f "${EXTRACTED_ROOT}/config.example.json" "${INSTALL_DIR}/config.example.json"

VENV_DIR="${INSTALL_DIR}/.venv"
if [ ! -d "$VENV_DIR" ]; then
  echo "Creating Python virtual environment..."
  python3 -m venv "$VENV_DIR"
fi

echo "Installing Python dependencies..."
"${VENV_DIR}/bin/python" -m pip install --upgrade pip -q
"${VENV_DIR}/bin/python" -m pip install -r "${INSTALL_DIR}/requirements.txt" -q

CONFIG_PATH="${INSTALL_DIR}/config.json"
RAW_KEYS="${GROQ_API_KEYS:-${GROQ_API_KEY:-}}"

if [ -z "$RAW_KEYS" ] && [ ! -f "$CONFIG_PATH" ] && [ -r /dev/tty ]; then
  printf "Paste Groq API key(s) comma-separated (or press Enter to set in GUI): " > /dev/tty
  IFS= read -r RAW_KEYS < /dev/tty || true
fi

if [ -n "${RAW_KEYS// }" ]; then
  RAW_KEYS="$RAW_KEYS" CONFIG_PATH="$CONFIG_PATH" python3 - <<'PY'
import json, os, re

raw = os.environ.get("RAW_KEYS", "")
keys = [k.strip() for k in re.split(r"[,\r\n]+", raw) if k.strip()]
if keys:
    cfg = {
        "api_keys": keys,
        "api_key": keys[0],
        "model": "openai/gpt-oss-120b",
        "vision_model": "qwen/qwen3.8-27b",
        "api_url": "https://api.groq.com/openai/v1/chat/completions",
        "temperature": 0.0,
        "auto_hide_seconds": 4.0,
        "enable_copy_trigger": True,
        "enable_hotkey_trigger": True,
        "enable_mouse_gesture": True,
        "hotkey": "q+w",
        "hotkey_mode": "vision",
    }
    with open(os.environ["CONFIG_PATH"], "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
PY
fi

# Stop existing background instance if running
pkill -f "${INSTALL_DIR}/main.py" >/dev/null 2>&1 || true

# Start detached in background so Terminal can be closed
cd "$INSTALL_DIR"
nohup "${VENV_DIR}/bin/python" "${INSTALL_DIR}/main.py" > "${INSTALL_DIR}/app.log" 2>&1 < /dev/null &
disown || true

echo "Clipboard AI Assistant started in the background!"
echo "Logs: ${INSTALL_DIR}/app.log | Default hotkey: Q+W"
if [ "$OS_NAME" = "Darwin" ]; then
  echo "macOS note: Grant Accessibility and Screen Recording permissions to Terminal/Python in System Settings -> Privacy & Security."
fi
