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

find_python_with_tk() {
  local candidates=()
  if [ "$OS_NAME" = "Darwin" ]; then
    for fw in /Library/Frameworks/Python.framework/Versions/3.*/bin/python3; do
      [ -x "$fw" ] && candidates+=("$fw")
    done
  fi
  for name in python3.14 python3.13 python3.12 python3.11 python3.10 python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if command -v "$name" >/dev/null 2>&1; then
      candidates+=("$(command -v "$name")")
    elif [ -x "$name" ]; then
      candidates+=("$name")
    fi
  done

  for py in "${candidates[@]}"; do
    if "$py" -c "import tkinter, venv" >/dev/null 2>&1; then
      echo "$py"
      return 0
    fi
  done
  return 1
}

PYTHON_BIN="$(find_python_with_tk || true)"
if [ -z "$PYTHON_BIN" ] && [ "$OS_NAME" = "Darwin" ] && command -v brew >/dev/null 2>&1; then
  echo "Installing python-tk via Homebrew..."
  brew install python-tk >/dev/null 2>&1 || true
  PYTHON_BIN="$(find_python_with_tk || true)"
fi

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: Python 3 with tkinter and venv support is required." >&2
  exit 1
fi

echo "Using Python: $PYTHON_BIN ($("$PYTHON_BIN" --version 2>&1))"

curl -fsSL "$REPO_ZIP_URL" -o "${TMP_DIR}/repo.zip"
"$PYTHON_BIN" -m zipfile -e "${TMP_DIR}/repo.zip" "${TMP_DIR}/extracted"
EXTRACTED_ROOT="$(find "${TMP_DIR}/extracted" -mindepth 1 -maxdepth 1 -type d | head -n 1)"

mkdir -p "$INSTALL_DIR"
cp -f "${EXTRACTED_ROOT}/main.py" "${INSTALL_DIR}/main.py"
cp -f "${EXTRACTED_ROOT}/requirements.txt" "${INSTALL_DIR}/requirements.txt"
cp -f "${EXTRACTED_ROOT}/config.example.json" "${INSTALL_DIR}/config.example.json"

VENV_DIR="${INSTALL_DIR}/.venv"
if [ -d "$VENV_DIR" ] && ! "${VENV_DIR}/bin/python" -c "import tkinter" >/dev/null 2>&1; then
  echo "Recreating virtual environment with tkinter-enabled Python..."
  rm -rf "$VENV_DIR"
fi

if [ ! -d "$VENV_DIR" ]; then
  echo "Creating Python virtual environment..."
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi

echo "Checking Python dependencies..."
if ! "${VENV_DIR}/bin/python" -c "import requests, PIL" >/dev/null 2>&1 || ( [ "$OS_NAME" = "Linux" ] && ! "${VENV_DIR}/bin/python" -c "import pystray, pynput" >/dev/null 2>&1 ) || ( [ "$OS_NAME" = "Darwin" ] && ! "${VENV_DIR}/bin/python" -c "import pynput" >/dev/null 2>&1 ); then
  echo "Installing Python dependencies..."
  "${VENV_DIR}/bin/python" -m pip install --disable-pip-version-check --prefer-binary -r "${INSTALL_DIR}/requirements.txt" -q
fi

CONFIG_PATH="${INSTALL_DIR}/config.json"
RAW_KEYS="${1:-${GROQ_API_KEYS:-${GROQ_API_KEY:-}}}"

if [ -n "${RAW_KEYS// }" ]; then
  RAW_KEYS="$RAW_KEYS" CONFIG_PATH="$CONFIG_PATH" "$PYTHON_BIN" - <<'PY'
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
        "enable_copy_trigger": False,
        "enable_hotkey_trigger": True,
        "hotkey": "z",
        "hotkey_mode": "vision",
    }
    with open(os.environ["CONFIG_PATH"], "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
PY
fi

# Stop existing background instance if running
pkill -f "${INSTALL_DIR}/main.py" >/dev/null 2>&1 || true
sleep 0.2

# Start detached in background so Terminal can be closed
cd "$INSTALL_DIR"
nohup "${VENV_DIR}/bin/python" "${INSTALL_DIR}/main.py" > "${INSTALL_DIR}/app.log" 2>&1 < /dev/null &
APP_PID=$!
disown || true

sleep 1
if ! kill -0 "$APP_PID" >/dev/null 2>&1; then
  echo "Error: Clipboard AI Assistant failed to start. Log output:" >&2
  cat "${INSTALL_DIR}/app.log" >&2 || true
  exit 1
fi

echo "Clipboard AI Assistant started in the background (PID ${APP_PID})!"
echo "Logs: ${INSTALL_DIR}/app.log | Default hotkey: Z"
if [ "$OS_NAME" = "Darwin" ]; then
  echo "macOS note: Grant Accessibility and Screen Recording permissions to Terminal/Python in System Settings -> Privacy & Security."
fi
