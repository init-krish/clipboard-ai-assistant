# Clipboard AI Assistant

Cross-platform desktop assistant for **Windows**, **macOS**, and **Ubuntu / Linux** using Groq (`openai/gpt-oss-120b` + `qwen/qwen3.8-27b`) with automatic multi-key quota pooling and `429` failover.

## Features
- **Multi-API Key Pool (`KeyPool`)**: Picks the key with the highest `x-ratelimit-remaining-tokens` and automatically fails over on `429`, `401`, or `403`.
- **Vision Mode (`Q+W` default hotkey)**: Captures the screen, transcribes via `qwen/qwen3.8-27b`, and solves via `openai/gpt-oss-120b`.
- **Copy Trigger**: Auto-queries on `Ctrl+C` (Windows/Linux) or `Cmd+C` (macOS).
- **Mouse Swipe Trigger**: Fast swipe from left edge to right edge of screen.
- **Floating HUD Overlay**: Non-focus-stealing, auto-hiding overlay (with Win32 `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE` and `SetWindowDisplayAffinity` on Windows).

## Configuration
Copy `config.example.json` to `config.json` (gitignored) and add your Groq API keys, or configure them in the **Settings** dialog on first launch, or pass `GROQ_API_KEYS="gsk_1,gsk_2,gsk_3"`.

## Local Run
```bash
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py
```
