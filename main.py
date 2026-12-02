"""
Clipboard AI Assistant - Cross-Platform Desktop Application (Windows, macOS, Linux)
Converted from Chrome Extension with 100% feature preservation + Vision Mode + Multi-Key Pool:
- Multi-API Key Pool:
  * Automatically picks the API key with the MAXIMUM remaining quota
  * Tracks live Groq rate limit headers (x-ratelimit-remaining-tokens / requests)
  * Seamless zero-downtime failover: if key A hits a rate limit (429), it immediately retries with key B
- Vision Mode on Hotkey (Z): Captures screen & queries Groq Vision (qwen/qwen3.8-27b)
  * NO Ctrl+C simulated
  * NO clipboard access
  * NO DOM interaction (completely immune to copy blockers)
- Text Mode on Copy: Auto-queries Groq LLM (openai/gpt-oss-120b) whenever text is copied
- Non-activating, click-through, always-on-top transparent HUD overlay
- Auto-hide after 4 seconds
- System tray icon (Windows/Linux) + full Settings UI & live API key testing
"""

import os
import sys
import json
import time
import io
import base64
import queue
import threading
import subprocess
import tempfile
import shutil
import ctypes
import tkinter as tk
from tkinter import messagebox, scrolledtext

import requests
from PIL import Image, ImageDraw, ImageGrab

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

if IS_WIN:
    from ctypes import wintypes
    import win32gui
    import win32con
    import win32api
    import win32clipboard
else:
    import fcntl

try:
    import pystray
except Exception:
    pystray = None

try:
    import keyboard as win_keyboard
except Exception:
    win_keyboard = None

try:
    from pynput import keyboard as pynput_keyboard, mouse as pynput_mouse
except Exception:
    pynput_keyboard = None
    pynput_mouse = None


UI_FONT = "Segoe UI" if IS_WIN else ("Helvetica Neue" if IS_MAC else "DejaVu Sans")
MONO_FONT = "Consolas" if IS_WIN else ("Menlo" if IS_MAC else "DejaVu Sans Mono")

if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULT_CONFIG = {
    "api_keys": [],
    "api_key": "",
    "model": "openai/gpt-oss-120b",
    "vision_model": "qwen/qwen3.8-27b",
    "api_url": "https://api.groq.com/openai/v1/chat/completions",
    "temperature": 0.0,
    "system_prompt": (
        "You are an expert quantitative aptitude solver (number system, averages, clocks, "
        "calendar, percentages, ratios, time and work, etc.).\n\n"
        "Process: Solve the problem fully and carefully in your private reasoning. Re-check "
        "the result by an independent method before answering. Watch for traps: remainders, "
        '"at least/at most", inclusive ranges, leap years, 12-hour vs 24-hour clocks, units.\n\n'
        "Output rules:\n"
        "- Return ONLY the final answer, nothing else.\n"
        '- Give the answer as a value, not an option letter (e.g. "37.5", not "(c)").\n'
        "- Numbers: plain digits, no units, no commas, no trailing text. Fractions as a/b, "
        'mixed numbers like "29 3/11". Times as H:MM. Days/names as one word.\n'
        "- If the question has several parts (a, b, c...), give them on one line separated by "
        "commas in order.\n"
        "- If the question has a flaw or is ambiguous, still give the single most likely "
        "intended answer. Never ask questions or add notes."
    ),
    "auto_hide_seconds": 4.0,
    "enable_copy_trigger": True,
    "enable_hotkey_trigger": True,
    "enable_mouse_gesture": True,
    "hotkey": "z",
    "hotkey_mode": "vision",
}


def parse_reset_seconds(val):
    """Parses Groq reset time headers like '1.42s', '2m30s', '150ms' into seconds."""
    if not val:
        return 30.0
    try:
        val = str(val).strip().lower()
        if val.endswith("ms"):
            return float(val[:-2]) / 1000.0
        if val.endswith("s") and not val.endswith("ms"):
            if "m" in val:
                parts = val[:-1].split("m")
                return float(parts[0]) * 60 + float(parts[1])
            return float(val[:-1])
        if val.endswith("m"):
            return float(val[:-1]) * 60
        return float(val)
    except Exception:
        return 30.0


class KeyPool:
    """
    Manages a pool of Groq API keys:
    - Tracks real-time remaining quota (tokens and requests)
    - Always selects the key with the MAXIMUM remaining quota
    - Implements automatic zero-downtime failover if a key hits rate limit (429)
    """

    def __init__(self, keys=None):
        self.lock = threading.Lock()
        self.keys_data = {}
        if keys:
            self.set_keys(keys)

    def set_keys(self, keys):
        with self.lock:
            valid_keys = []
            seen = set()
            for k in keys:
                if isinstance(k, str):
                    clean_k = k.strip()
                    if clean_k and clean_k not in seen:
                        seen.add(clean_k)
                        valid_keys.append(clean_k)

            new_data = {}
            for k in valid_keys:
                if k in self.keys_data:
                    new_data[k] = self.keys_data[k]
                else:
                    new_data[k] = {
                        "remaining_tokens": 1000000,
                        "remaining_requests": 1000,
                        "reset_time": 0.0,
                        "last_used": 0.0,
                        "total_success": 0,
                    }
            self.keys_data = new_data

    def get_all_keys(self):
        with self.lock:
            return list(self.keys_data.keys())

    def get_best_key(self, exclude=None):
        """Returns the key with the highest remaining quota that is not currently in cooldown."""
        with self.lock:
            if not self.keys_data:
                return None

            exclude_set = exclude if exclude else set()
            now = time.time()

            candidates = [k for k in self.keys_data if k not in exclude_set]
            if not candidates:
                return None

            available = [
                k for k in candidates if self.keys_data[k]["reset_time"] <= now
            ]

            if available:
                available.sort(
                    key=lambda k: (
                        self.keys_data[k]["remaining_tokens"],
                        -self.keys_data[k]["last_used"],
                    ),
                    reverse=True,
                )
                chosen = available[0]
                self.keys_data[chosen]["last_used"] = now
                return chosen

            candidates.sort(key=lambda k: self.keys_data[k]["reset_time"])
            chosen = candidates[0]
            wait_sec = max(0.0, self.keys_data[chosen]["reset_time"] - now)

        if 0 < wait_sec < 4.0:
            time.sleep(wait_sec + 0.1)

        with self.lock:
            if chosen in self.keys_data:
                self.keys_data[chosen]["last_used"] = time.time()
        return chosen

    def update_stats(self, key, headers):
        """Updates key quota based on actual headers returned by Groq."""
        with self.lock:
            if key not in self.keys_data:
                return
            now = time.time()
            data = self.keys_data[key]
            data["total_success"] += 1

            try:
                rem_tok = headers.get("x-ratelimit-remaining-tokens")
                if rem_tok is not None:
                    data["remaining_tokens"] = int(rem_tok)

                rem_req = headers.get("x-ratelimit-remaining-requests")
                if rem_req is not None:
                    data["remaining_requests"] = int(rem_req)

                reset_header = headers.get("x-ratelimit-reset-tokens")
                if reset_header:
                    sec = parse_reset_seconds(reset_header)
                    data["reset_time"] = now + sec
            except Exception:
                pass

    def mark_rate_limited(self, key, headers=None, default_cooldown=30.0):
        """Marks a key as rate-limited so requests fail over to the next key."""
        with self.lock:
            if key not in self.keys_data:
                return
            now = time.time()
            cooldown = default_cooldown
            if headers:
                try:
                    retry_after = headers.get("retry-after")
                    if retry_after:
                        cooldown = float(retry_after)
                    else:
                        reset_tok = headers.get("x-ratelimit-reset-tokens")
                        if reset_tok:
                            sec = parse_reset_seconds(reset_tok)
                            if sec > 0:
                                cooldown = sec
                except Exception:
                    pass

            self.keys_data[key]["remaining_tokens"] = 0
            self.keys_data[key]["reset_time"] = now + cooldown

    def get_summary(self):
        with self.lock:
            now = time.time()
            total = len(self.keys_data)
            active = sum(
                1 for d in self.keys_data.values() if d["reset_time"] <= now
            )
            return total, active


def extract_keys_from_config(config):
    """Combines api_keys list, single api_key, and GROQ_API_KEYS env var into a clean list."""
    keys = []
    if "api_keys" in config and isinstance(config["api_keys"], list):
        keys.extend(config["api_keys"])
    if (
        "api_key" in config
        and isinstance(config["api_key"], str)
        and config["api_key"].strip()
    ):
        keys.append(config["api_key"].strip())

    if not keys:
        env_keys = os.environ.get("GROQ_API_KEYS", "") or os.environ.get(
            "GROQ_API_KEY", ""
        )
        for line in env_keys.splitlines():
            for part in line.split(","):
                if part.strip():
                    keys.append(part.strip())

    seen = set()
    deduped = []
    for k in keys:
        if isinstance(k, str):
            clean = k.strip()
            if clean and clean not in seen:
                seen.add(clean)
                deduped.append(clean)
    return deduped


def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            config = dict(DEFAULT_CONFIG)
            config.update(data)
            return config
        except Exception as e:
            print(f"Error loading config, using defaults: {e}")
    return dict(DEFAULT_CONFIG)


def save_config(config):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        return True
    except Exception as e:
        print(f"Error saving config: {e}")
        return False


def _grab_screen_image():
    """Captures the primary display as a PIL Image across Windows, macOS, and Linux."""
    try:
        return ImageGrab.grab(all_screens=False)
    except Exception as primary_err:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp_path = tmp.name
        try:
            if IS_MAC and shutil.which("screencapture"):
                subprocess.run(
                    ["screencapture", "-x", tmp_path], check=True, timeout=10
                )
                return Image.open(tmp_path).copy()
            if IS_LINUX:
                for cmd in (
                    ["grim", tmp_path],
                    ["scrot", tmp_path],
                    ["gnome-screenshot", "-f", tmp_path],
                    ["import", "-window", "root", tmp_path],
                ):
                    if shutil.which(cmd[0]):
                        subprocess.run(cmd, check=True, timeout=10)
                        return Image.open(tmp_path).copy()
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
        raise primary_err


def capture_screen_base64(quality=90, max_dimension=2048):
    """Captures the screen and returns a compressed JPEG as a base64-encoded string."""
    try:
        screenshot = _grab_screen_image()
        w, h = screenshot.size
        if max(w, h) > max_dimension:
            scale = max_dimension / max(w, h)
            new_w, new_h = int(w * scale), int(h * scale)
            screenshot = screenshot.resize((new_w, new_h), Image.Resampling.LANCZOS)

        buffer = io.BytesIO()
        screenshot.convert("RGB").save(buffer, format="JPEG", quality=quality)
        return base64.b64encode(buffer.getvalue()).decode("utf-8")
    except Exception as e:
        print(f"Screen capture error: {e}")
        raise RuntimeError(f"Screen capture failed: {e}")


def query_groq_with_pool(payload, config, key_pool, is_vision=False):
    """
    Executes a Groq API request using the KeyPool:
    - Selects the key with MAXIMUM remaining quota
    - Automatically fails over to the next key if 429 or quota limit is reached
    """
    all_keys = key_pool.get_all_keys()
    if not all_keys:
        raise ValueError("No API key set. Open Settings to configure.")

    url = config.get("api_url", "https://api.groq.com/openai/v1/chat/completions")
    max_attempts = len(all_keys)
    tried_keys = set()
    last_error = None

    for _attempt in range(max_attempts):
        key = key_pool.get_best_key(exclude=tried_keys)
        if not key:
            break
        tried_keys.add(key)

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }

        try:
            timeout_sec = 35 if is_vision else 25
            response = requests.post(
                url, headers=headers, json=payload, timeout=timeout_sec
            )

            if response.status_code == 429:
                key_pool.mark_rate_limited(key, response.headers)
                print(
                    f"[KeyPool] Key ...{key[-6:]} hit 429 rate limit. "
                    "Failing over to next key with highest quota..."
                )
                last_error = f"Rate limit 429 on key ...{key[-6:]}"
                continue

            if response.status_code == 401:
                key_pool.mark_rate_limited(key, default_cooldown=3600)
                print(
                    f"[KeyPool] Key ...{key[-6:]} is invalid (401). "
                    "Failing over to next key..."
                )
                last_error = f"Invalid API key 401 (...{key[-6:]})"
                continue

            if response.status_code == 403:
                key_pool.mark_rate_limited(key, default_cooldown=3600)
                print(
                    f"[KeyPool] Key ...{key[-6:]} has model blocked at project level (403). "
                    "Failing over to next key..."
                )
                last_error = f"Model blocked at project level on key ...{key[-6:]} (403)"
                continue

            if response.status_code != 200:
                try:
                    err_detail = response.json().get("error", {}).get(
                        "message", response.text[:140]
                    )
                except Exception:
                    err_detail = response.text[:140]
                print(f"API Error {response.status_code}: {err_detail}")
                raise RuntimeError(f"{response.status_code}: {err_detail}")

            key_pool.update_stats(key, response.headers)
            data = response.json()
            choices = data.get("choices", [])
            if choices and len(choices) > 0:
                return choices[0].get("message", {}).get("content", "").strip()
            raise RuntimeError("No response choice from LLM API")

        except requests.exceptions.RequestException as e:
            last_error = f"Network request error: {str(e)}"
            continue

    raise RuntimeError(
        f"All {len(all_keys)} API keys exhausted or failed. Last error: {last_error}"
    )


def query_llm_text(prompt_text, config, key_pool):
    """Sends text prompt to Groq using the KeyPool."""
    model = config.get("model", "openai/gpt-oss-120b")
    system_prompt = config.get("system_prompt", DEFAULT_CONFIG["system_prompt"])
    temp = float(config.get("temperature", 0.0))

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Question: {prompt_text}"},
        ],
        "temperature": temp,
    }
    return query_groq_with_pool(payload, config, key_pool, is_vision=False)


def extract_question_from_image(b64_image, config, key_pool):
    """Uses the Vision model purely to transcribe the active question and options from the screenshot."""
    vision_model = config.get("vision_model", "qwen/qwen3.8-27b")
    ocr_system_prompt = (
        "You are a precise OCR and math transcription assistant. Your ONLY job is to "
        "transcribe the active question and its answer options from the screen image."
    )
    ocr_user_prompt = (
        "Transcribe the active question or problem and all visible answer options from this "
        "screenshot verbatim. Preserve all numbers, fractions, exponents, symbols, units, and "
        "option labels exactly. If there is a diagram or table, describe its exact values and "
        "labels clearly in text. Do NOT solve the question and do NOT add any explanation or "
        "extra commentary."
    )

    payload = {
        "model": vision_model,
        "messages": [
            {"role": "system", "content": ocr_system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": ocr_user_prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"},
                    },
                ],
            },
        ],
        "temperature": 0.0,
        "max_tokens": 1024,
    }
    return query_groq_with_pool(payload, config, key_pool, is_vision=True)


def query_llm_vision(b64_image, config, key_pool):
    """Two-step Vision pipeline: transcribes question via Vision model, then solves with Text LLM."""
    extracted_question = extract_question_from_image(b64_image, config, key_pool)
    if not extracted_question or not extracted_question.strip():
        raise RuntimeError("Could not extract any question text from screen")
    return query_llm_text(extracted_question.strip(), config, key_pool)


class OverlayHUD:
    """
    Transparent, click-through, non-activating always-on-top floating HUD window.
    """

    def __init__(self, root):
        self.root = root
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.88)
        self.root.configure(bg="#181818")
        self.root.withdraw()

        self.container = tk.Frame(
            self.root,
            bg="#181818",
            highlightthickness=1,
            highlightbackground="#333333",
            padx=8,
            pady=3,
        )
        self.container.pack(fill="both", expand=True)

        self.label = tk.Label(
            self.container,
            text="",
            bg="#181818",
            fg="#e0e0e0",
            font=(UI_FONT, 9, "bold"),
            justify="left",
            wraplength=220,
        )
        self.label.pack(fill="both", expand=True)

        self.hide_timer_id = None
        self.hwnd = None

        self.root.update_idletasks()
        if IS_WIN:
            self._setup_win32_styles()

    def _setup_win32_styles(self):
        hwnd = win32gui.GetParent(self.root.winfo_id())
        if hwnd == 0:
            hwnd = self.root.winfo_id()
        self.hwnd = hwnd

        ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        ex_style |= (
            win32con.WS_EX_TRANSPARENT
            | win32con.WS_EX_NOACTIVATE
            | win32con.WS_EX_TOOLWINDOW
            | win32con.WS_EX_TOPMOST
        )
        win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, ex_style)

        try:
            WDA_EXCLUDEFROMCAPTURE = 17
            user32 = ctypes.windll.user32
            user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception as e:
            print(f"[Warn] SetWindowDisplayAffinity failed: {e}")

    def show_message(self, text, auto_hide=True, duration=4.0):
        if self.hide_timer_id is not None:
            self.root.after_cancel(self.hide_timer_id)
            self.hide_timer_id = None

        self.label.configure(text=text)
        self.root.update_idletasks()

        req_w = max(60, min(self.container.winfo_reqwidth() + 4, 250))
        req_h = self.container.winfo_reqheight() + 2

        if IS_WIN:
            try:
                monitor = win32api.MonitorFromWindow(win32gui.GetDesktopWindow())
                work_area = win32api.GetMonitorInfo(monitor)["Work"]
                work_right = work_area[2]
                work_bottom = work_area[3]
            except Exception:
                work_right = self.root.winfo_screenwidth()
                work_bottom = self.root.winfo_screenheight() - 40

            pos_x = work_right - req_w - 4
            pos_y = work_bottom - req_h - 4

            win32gui.SetWindowPos(
                self.hwnd,
                win32con.HWND_TOPMOST,
                pos_x,
                pos_y,
                req_w,
                req_h,
                win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
            )
        else:
            work_right = self.root.winfo_screenwidth()
            work_bottom = self.root.winfo_screenheight() - 48
            pos_x = max(0, work_right - req_w - 8)
            pos_y = max(0, work_bottom - req_h - 8)
            self.root.geometry(f"{req_w}x{req_h}+{pos_x}+{pos_y}")
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.root.lift()

        if auto_hide:
            ms = int(duration * 1000)
            self.hide_timer_id = self.root.after(ms, self.hide)

    def hide(self):
        if self.hide_timer_id is not None:
            self.root.after_cancel(self.hide_timer_id)
            self.hide_timer_id = None
        if IS_WIN and self.hwnd:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        elif not IS_WIN:
            self.root.withdraw()


class SettingsDialog:
    """Settings GUI window with Multi-Key Pool support and live diagnostics."""

    def __init__(self, parent, config, key_pool, on_save_callback):
        self.parent = parent
        self.config = config
        self.key_pool = key_pool
        self.on_save = on_save_callback

        self.win = tk.Toplevel(parent)
        self.win.title("Clipboard AI Settings")
        self.win.geometry("520x630")
        self.win.resizable(False, False)
        self.win.configure(bg="#f8f9fa")
        self.win.attributes("-topmost", True)

        self._build_ui()

    def _build_ui(self):
        pad_opts = {"padx": 16, "pady": 4}

        title_lbl = tk.Label(
            self.win,
            text="Clipboard AI Assistant Settings",
            font=(UI_FONT, 13, "bold"),
            bg="#f8f9fa",
            fg="#212529",
        )
        title_lbl.pack(anchor="w", padx=16, pady=(12, 2))

        sub_lbl = tk.Label(
            self.win,
            text=(
                "Multi-API Key Pool automatically selects the key with the highest quota "
                "and fails over seamlessly."
            ),
            font=(UI_FONT, 9),
            bg="#f8f9fa",
            fg="#6c757d",
            wraplength=480,
        )
        sub_lbl.pack(anchor="w", padx=16, pady=(0, 6))

        api_frame = tk.LabelFrame(
            self.win,
            text="API Key Pool (Paste 1 or multiple keys)",
            bg="#f8f9fa",
            font=(UI_FONT, 9, "bold"),
        )
        api_frame.pack(fill="x", **pad_opts)

        keys_lbl = tk.Label(
            api_frame,
            text="Enter Groq API Keys (one per line):",
            bg="#f8f9fa",
            font=(UI_FONT, 8),
        )
        keys_lbl.pack(anchor="w", padx=8, pady=(2, 0))

        self.keys_text = scrolledtext.ScrolledText(
            api_frame, height=4, width=54, font=(MONO_FONT, 8)
        )
        self.keys_text.pack(fill="x", padx=8, pady=4)

        existing_keys = extract_keys_from_config(self.config)
        self.keys_text.insert("1.0", "\n".join(existing_keys))

        _total_k, _active_k = self.key_pool.get_summary()
        self.pool_status_lbl = tk.Label(
            api_frame,
            text=f"Pool Status: {len(existing_keys)} key(s) configured | Highest quota used first",
            bg="#f8f9fa",
            fg="#0d6efd",
            font=(UI_FONT, 8),
        )
        self.pool_status_lbl.pack(anchor="w", padx=8, pady=(0, 4))

        model_frame = tk.Frame(api_frame, bg="#f8f9fa")
        model_frame.pack(fill="x", padx=8, pady=2)

        tk.Label(
            model_frame, text="Text Model:", bg="#f8f9fa", font=(UI_FONT, 9)
        ).grid(row=0, column=0, sticky="w", pady=2)
        self.model_var = tk.StringVar(
            value=self.config.get("model", "openai/gpt-oss-120b")
        )
        self.model_entry = tk.Entry(
            model_frame, textvariable=self.model_var, width=28, font=(UI_FONT, 9)
        )
        self.model_entry.grid(row=0, column=1, sticky="ew", padx=8, pady=2)

        tk.Label(
            model_frame, text="Vision Model:", bg="#f8f9fa", font=(UI_FONT, 9)
        ).grid(row=1, column=0, sticky="w", pady=2)
        self.vision_model_var = tk.StringVar(
            value=self.config.get("vision_model", "qwen/qwen3.8-27b")
        )
        self.vision_model_entry = tk.Entry(
            model_frame,
            textvariable=self.vision_model_var,
            width=28,
            font=(UI_FONT, 9),
        )
        self.vision_model_entry.grid(row=1, column=1, sticky="ew", padx=8, pady=2)

        trig_frame = tk.LabelFrame(
            self.win,
            text="Triggers & Shortcuts",
            bg="#f8f9fa",
            font=(UI_FONT, 9, "bold"),
        )
        trig_frame.pack(fill="x", **pad_opts)

        tk.Label(
            trig_frame,
            text="Hotkey (Z) Operating Mode:",
            bg="#f8f9fa",
            font=(UI_FONT, 9, "bold"),
        ).pack(anchor="w", padx=8, pady=(4, 2))

        self.hotkey_mode_var = tk.StringVar(
            value=self.config.get("hotkey_mode", "vision")
        )

        rb_vision = tk.Radiobutton(
            trig_frame,
            text="Vision Mode (Captures screen directly; NO copy/clipboard needed)",
            variable=self.hotkey_mode_var,
            value="vision",
            bg="#f8f9fa",
            font=(UI_FONT, 9),
        )
        rb_vision.pack(anchor="w", padx=16, pady=1)

        rb_text = tk.Radiobutton(
            trig_frame,
            text="Text Mode (Simulates Copy and reads clipboard)",
            variable=self.hotkey_mode_var,
            value="text",
            bg="#f8f9fa",
            font=(UI_FONT, 9),
        )
        rb_text.pack(anchor="w", padx=16, pady=1)

        self.copy_trig_var = tk.BooleanVar(
            value=self.config.get("enable_copy_trigger", True)
        )
        cb_copy = tk.Checkbutton(
            trig_frame,
            text="Auto-query on Copy (Ctrl+C / Cmd+C)",
            variable=self.copy_trig_var,
            bg="#f8f9fa",
            font=(UI_FONT, 9),
        )
        cb_copy.pack(anchor="w", padx=8, pady=(4, 2))

        self.hotkey_trig_var = tk.BooleanVar(
            value=self.config.get("enable_hotkey_trigger", True)
        )
        cb_hotkey = tk.Checkbutton(
            trig_frame,
            text="Enable Secret Hotkey:",
            variable=self.hotkey_trig_var,
            bg="#f8f9fa",
            font=(UI_FONT, 9),
        )
        cb_hotkey.pack(anchor="w", padx=8, pady=2)

        hotkey_sub = tk.Frame(trig_frame, bg="#f8f9fa")
        hotkey_sub.pack(anchor="w", padx=28, pady=(0, 4))
        self.hotkey_var = tk.StringVar(value=self.config.get("hotkey", "z"))
        tk.Entry(
            hotkey_sub, textvariable=self.hotkey_var, width=12, font=(UI_FONT, 9)
        ).pack(side="left")
        tk.Label(
            hotkey_sub,
            text="(press simultaneously)",
            bg="#f8f9fa",
            fg="#6c757d",
            font=(UI_FONT, 8),
        ).pack(side="left", padx=4)

        self.mouse_gesture_var = tk.BooleanVar(
            value=self.config.get("enable_mouse_gesture", True)
        )
        cb_mouse = tk.Checkbutton(
            trig_frame,
            text="Enable Fast Mouse Swipe (Left of screen \u2192 Right of screen)",
            variable=self.mouse_gesture_var,
            bg="#f8f9fa",
            font=(UI_FONT, 9),
        )
        cb_mouse.pack(anchor="w", padx=8, pady=(2, 4))

        self.status_lbl = tk.Label(
            self.win, text="", font=(UI_FONT, 9), bg="#f8f9fa", wraplength=480
        )
        self.status_lbl.pack(pady=4)

        btn_frame = tk.Frame(self.win, bg="#f8f9fa")
        btn_frame.pack(fill="x", padx=16, pady=(6, 12))

        test_pool_btn = tk.Button(
            btn_frame,
            text="Test Key Pool",
            command=self._test_key_pool,
            bg="#e9ecef",
            relief="groove",
            font=(UI_FONT, 9),
            padx=8,
            pady=3,
        )
        test_pool_btn.pack(side="left")

        save_btn = tk.Button(
            btn_frame,
            text="Save Settings",
            command=self._save,
            bg="#0d6efd",
            fg="white",
            relief="flat",
            font=(UI_FONT, 9, "bold"),
            padx=14,
            pady=4,
        )
        save_btn.pack(side="right", padx=(8, 0))

        cancel_btn = tk.Button(
            btn_frame,
            text="Close",
            command=self.win.destroy,
            bg="#f8f9fa",
            relief="groove",
            font=(UI_FONT, 9),
            padx=10,
            pady=4,
        )
        cancel_btn.pack(side="right")

    def _get_input_keys(self):
        raw_text = self.keys_text.get("1.0", tk.END).strip()
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        keys = []
        for line in lines:
            parts = [p.strip() for p in line.split(",") if p.strip()]
            keys.extend(parts)
        return keys

    def _test_key_pool(self):
        keys = self._get_input_keys()
        if not keys:
            self.status_lbl.configure(
                text="Please enter at least one API key first.", fg="#dc3545"
            )
            return

        self.status_lbl.configure(
            text=f"Testing {len(keys)} key(s) in pool...", fg="#0d6efd"
        )
        self.win.update_idletasks()

        test_config = dict(self.config)
        test_config["model"] = self.model_var.get().strip()

        def run_test():
            results = []
            for idx, k in enumerate(keys, 1):
                headers = {
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {k}",
                }
                payload = {
                    "model": test_config["model"],
                    "messages": [{"role": "user", "content": "Ping"}],
                    "max_tokens": 5,
                }
                url = test_config.get(
                    "api_url", "https://api.groq.com/openai/v1/chat/completions"
                )
                try:
                    res = requests.post(
                        url, headers=headers, json=payload, timeout=12
                    )
                    if res.status_code == 200:
                        rem = res.headers.get("x-ratelimit-remaining-tokens", "?")
                        results.append(f"Key {idx}: OK ({rem} tok left)")
                    elif res.status_code == 429:
                        results.append(f"Key {idx}: 429 Rate Limited")
                    elif res.status_code == 401:
                        results.append(f"Key {idx}: 401 Invalid")
                    elif res.status_code == 403:
                        results.append(
                            f"Key {idx}: 403 Blocked (Enable in Groq Settings)"
                        )
                    else:
                        results.append(f"Key {idx}: Error {res.status_code}")
                except Exception:
                    results.append(f"Key {idx}: Network Error")

            summary_str = " | ".join(results)
            self.win.after(
                0,
                lambda: self.status_lbl.configure(
                    text=summary_str,
                    fg="#198754" if "OK" in summary_str else "#dc3545",
                ),
            )

        threading.Thread(target=run_test, daemon=True).start()

    def _save(self):
        keys = self._get_input_keys()
        self.config["api_keys"] = keys
        self.config["api_key"] = keys[0] if keys else ""
        self.config["model"] = self.model_var.get().strip()
        self.config["vision_model"] = self.vision_model_var.get().strip()
        self.config["hotkey_mode"] = self.hotkey_mode_var.get()
        self.config["enable_copy_trigger"] = self.copy_trig_var.get()
        self.config["enable_hotkey_trigger"] = self.hotkey_trig_var.get()
        self.config["enable_mouse_gesture"] = self.mouse_gesture_var.get()
        self.config["hotkey"] = self.hotkey_var.get().strip().lower()

        if save_config(self.config):
            self.key_pool.set_keys(keys)
            self.status_lbl.configure(
                text=f"Settings saved! {len(keys)} key(s) active in pool.",
                fg="#198754",
            )
            self.on_save(self.config)
            self.win.after(1200, self.win.destroy)
        else:
            self.status_lbl.configure(
                text="Failed to save config.json", fg="#dc3545"
            )


class ClipboardAIAssistant:
    """
    Main application orchestrator:
    - Oversees Tkinter overlay
    - Multi-API Key Pool (Quota tracking + 429 auto-failover)
    - Background clipboard listener (for Copy text queries)
    - Secret Z hotkey hook (Vision Screen Capture or Text)
    - System tray icon (Windows/Linux)
    """

    def __init__(self, force_settings=False):
        self.config = load_config()
        self.key_pool = KeyPool(extract_keys_from_config(self.config))
        self.is_active = True
        self.is_internal_copy = False
        self.last_processed_text = ""
        self.last_trigger_time = 0
        self.force_settings = force_settings

        self.root = tk.Tk()
        self.root.withdraw()

        if IS_MAC:
            try:
                self.root.createcommand(
                    "tk::mac::ShowPreferences", self.open_settings
                )
            except Exception:
                pass

        self.hud = OverlayHUD(self.root)
        self.tray_icon = None
        self.hotkey_handle = None
        self.pynput_listener = None
        self.process_lock = threading.Lock()
        self._ui_queue = queue.SimpleQueue()

    def _ui(self, fn):
        self._ui_queue.put(fn)

    def _drain_ui_queue(self):
        while True:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as e:
                print(f"[Warn] UI callback failed: {e}")
        self.root.after(40, self._drain_ui_queue)

    def start(self):
        self.root.after(40, self._drain_ui_queue)
        self._setup_tray()
        self._setup_hotkeys()
        self._start_clipboard_listener()
        self._start_mouse_gesture_listener()

        if self.force_settings or not self.key_pool.get_all_keys():
            self.root.after(800, self.open_settings)

        self.root.mainloop()

    def _setup_hotkeys(self):
        if self.hotkey_handle and win_keyboard:
            try:
                win_keyboard.remove_hotkey(self.hotkey_handle)
            except Exception:
                pass
            self.hotkey_handle = None

        if self.pynput_listener is not None:
            try:
                self.pynput_listener.stop()
            except Exception:
                pass
            self.pynput_listener = None

        if not self.config.get("enable_hotkey_trigger", True):
            return

        hk = self.config.get("hotkey", "z").strip().lower()
        if IS_WIN and win_keyboard:
            try:
                self.hotkey_handle = win_keyboard.add_hotkey(
                    hk, self._on_secret_hotkey, suppress=False
                )
                print(
                    f"[Info] Registered hotkey: {hk} "
                    f"(Mode: {self.config.get('hotkey_mode', 'vision')})"
                )
            except Exception as e:
                print(f"[Error] Failed to register hotkey '{hk}': {e}")
            return

        if pynput_keyboard:
            target_keys = {part.strip() for part in hk.split("+") if part.strip()}
            pressed = set()
            combo_armed = True

            def _key_name(key):
                if hasattr(key, "char") and key.char:
                    return key.char.lower()
                if hasattr(key, "name") and key.name:
                    name = key.name.lower()
                    for prefix in ("_l", "_r"):
                        if name.endswith(prefix):
                            name = name[:-2]
                    return name
                return ""

            def on_press(key):
                nonlocal combo_armed
                name = _key_name(key)
                if name:
                    pressed.add(name)
                if combo_armed and target_keys and target_keys.issubset(pressed):
                    combo_armed = False
                    self._ui(self._on_secret_hotkey)

            def on_release(key):
                nonlocal combo_armed
                name = _key_name(key)
                pressed.discard(name)
                if not target_keys.issubset(pressed):
                    combo_armed = True

            try:
                self.pynput_listener = pynput_keyboard.Listener(
                    on_press=on_press, on_release=on_release
                )
                self.pynput_listener.daemon = True
                self.pynput_listener.start()
                print(
                    f"[Info] Registered cross-platform hotkey: {hk} "
                    f"(Mode: {self.config.get('hotkey_mode', 'vision')})"
                )
            except Exception as e:
                print(f"[Error] Failed to register hotkey '{hk}': {e}")

    def _on_secret_hotkey(self):
        if not self.is_active or not self.config.get("enable_hotkey_trigger", True):
            return

        mode = self.config.get("hotkey_mode", "vision")
        if mode == "vision":
            self.process_screen_vision()
        else:
            self._grab_and_solve_clipboard()

    def process_screen_vision(self):
        """Captures the screen and queries Vision LLM with auto-failover across key pool."""
        now = time.time()
        if now - self.last_trigger_time < 1.5:
            return
        self.last_trigger_time = now

        self._ui(self.hud.hide)

        def vision_worker():
            time.sleep(0.06)
            try:
                b64_img = capture_screen_base64()
                self._ui(
                    lambda: self.hud.show_message(
                        "Reading screen...", auto_hide=False
                    )
                )

                extracted_question = extract_question_from_image(
                    b64_img, self.config, self.key_pool
                )
                if not extracted_question or not extracted_question.strip():
                    raise RuntimeError("Could not extract question text from screen")

                self._ui(
                    lambda: self.hud.show_message("Solving...", auto_hide=False)
                )
                answer = query_llm_text(
                    extracted_question.strip(), self.config, self.key_pool
                )
                duration = float(self.config.get("auto_hide_seconds", 4.0))
                self._ui(
                    lambda: self.hud.show_message(
                        answer, auto_hide=True, duration=duration
                    )
                )
            except Exception as e:
                err_msg = str(e)
                self._ui(
                    lambda: self.hud.show_message(
                        f"Vision Error: {err_msg}", auto_hide=True, duration=6.0
                    )
                )

        threading.Thread(target=vision_worker, daemon=True).start()

    def _simulate_copy(self):
        if IS_WIN and win_keyboard:
            win_keyboard.send("ctrl+c")
            return
        if pynput_keyboard:
            ctrl = pynput_keyboard.Controller()
            mod = (
                pynput_keyboard.Key.cmd
                if IS_MAC
                else pynput_keyboard.Key.ctrl
            )
            with ctrl.pressed(mod):
                ctrl.press("c")
                ctrl.release("c")

    def _grab_and_solve_clipboard(self):
        def grab_worker():
            self.is_internal_copy = True
            try:
                self._simulate_copy()
                time.sleep(0.08)
                text = self._read_clipboard_text()
                if text and text.strip():
                    self._ui(lambda t=text.strip(): self.process_text(t))
            finally:
                time.sleep(0.05)
                self.is_internal_copy = False

        threading.Thread(target=grab_worker, daemon=True).start()

    def _start_clipboard_listener(self):
        def listener_loop():
            if IS_WIN:
                last_seq = ctypes.windll.user32.GetClipboardSequenceNumber()
                while True:
                    time.sleep(0.08)
                    try:
                        curr_seq = ctypes.windll.user32.GetClipboardSequenceNumber()
                        if curr_seq != last_seq:
                            last_seq = curr_seq
                            if not self.is_active or not self.config.get(
                                "enable_copy_trigger", True
                            ):
                                continue
                            if self.is_internal_copy:
                                continue
                            time.sleep(0.05)
                            text = self._read_clipboard_text()
                            if text and text.strip():
                                self._ui(lambda t=text.strip(): self.process_text(t))
                    except Exception:
                        time.sleep(0.2)
            else:
                last_clip = self._read_clipboard_text()
                while True:
                    time.sleep(0.25)
                    try:
                        if not self.is_active or not self.config.get(
                            "enable_copy_trigger", True
                        ):
                            continue
                        if self.is_internal_copy:
                            continue
                        text = self._read_clipboard_text()
                        if text != last_clip:
                            last_clip = text
                            if text and text.strip():
                                self._ui(lambda t=text.strip(): self.process_text(t))
                    except Exception:
                        time.sleep(0.3)

        threading.Thread(target=listener_loop, daemon=True).start()

    def _start_mouse_gesture_listener(self):
        """Detects a fast mouse swipe from the left edge of the screen to the right edge."""

        def gesture_loop():
            left_seen_time = 0.0
            mouse_ctrl = (
                pynput_mouse.Controller()
                if (not IS_WIN and pynput_mouse)
                else None
            )
            cached_width = 1
            if not IS_WIN:
                try:
                    cached_width = max(1, self.root.winfo_screenwidth())
                except Exception:
                    cached_width = 1920

            while True:
                time.sleep(0.02)
                try:
                    if not self.is_active or not self.config.get(
                        "enable_mouse_gesture", True
                    ):
                        left_seen_time = 0.0
                        continue

                    if IS_WIN:
                        x, y = win32api.GetCursorPos()
                        try:
                            monitor = win32api.MonitorFromPoint(
                                (x, y), win32con.MONITOR_DEFAULTTONEAREST
                            )
                            mon_rect = win32api.GetMonitorInfo(monitor)["Monitor"]
                            mon_left = mon_rect[0]
                            mon_width = max(1, mon_rect[2] - mon_left)
                        except Exception:
                            mon_left = 0
                            mon_width = max(
                                1, win32api.GetSystemMetrics(win32con.SM_CXSCREEN)
                            )
                    elif mouse_ctrl is not None:
                        x, _y = mouse_ctrl.position
                        mon_left = 0
                        mon_width = cached_width
                    else:
                        time.sleep(0.2)
                        continue

                    rel_x = (x - mon_left) / mon_width
                    now = time.time()

                    if rel_x <= 0.15:
                        left_seen_time = now
                    elif rel_x >= 0.85 and left_seen_time > 0.0:
                        if now - left_seen_time <= 0.65:
                            left_seen_time = 0.0
                            self._ui(self.process_screen_vision)
                        else:
                            left_seen_time = 0.0
                except Exception:
                    time.sleep(0.1)

        threading.Thread(target=gesture_loop, daemon=True).start()

    def _read_clipboard_text(self):
        if IS_WIN:
            try:
                win32clipboard.OpenClipboard()
                if win32clipboard.IsClipboardFormatAvailable(
                    win32clipboard.CF_UNICODETEXT
                ):
                    data = win32clipboard.GetClipboardData(
                        win32clipboard.CF_UNICODETEXT
                    )
                else:
                    data = ""
                win32clipboard.CloseClipboard()
                return data
            except Exception:
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass
                return ""

        if IS_MAC:
            try:
                res = subprocess.run(
                    ["pbpaste"], capture_output=True, text=True, timeout=1.5
                )
                return res.stdout if res.returncode == 0 else ""
            except Exception:
                return ""

        if IS_LINUX:
            cmds = []
            if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
                cmds.append(["wl-paste", "--no-newline"])
            if shutil.which("xclip"):
                cmds.append(["xclip", "-o", "-selection", "clipboard"])
            if shutil.which("xsel"):
                cmds.append(["xsel", "-ob"])
            for cmd in cmds:
                try:
                    res = subprocess.run(
                        cmd, capture_output=True, text=True, timeout=1.5
                    )
                    if res.returncode == 0:
                        return res.stdout
                except Exception:
                    pass
        return ""

    def process_text(self, text):
        now = time.time()
        if text == self.last_processed_text and (now - self.last_trigger_time < 1.5):
            return

        self.last_processed_text = text
        self.last_trigger_time = now

        self._ui(lambda: self.hud.show_message("Thinking...", auto_hide=False))

        def solve_worker():
            try:
                answer = query_llm_text(text, self.config, self.key_pool)
                duration = float(self.config.get("auto_hide_seconds", 4.0))
                self._ui(
                    lambda: self.hud.show_message(
                        answer, auto_hide=True, duration=duration
                    )
                )
            except Exception as e:
                err_msg = str(e)
                self._ui(
                    lambda: self.hud.show_message(
                        f"Error: {err_msg}", auto_hide=True, duration=6.0
                    )
                )

        threading.Thread(target=solve_worker, daemon=True).start()

    def _setup_tray(self):
        # On macOS, Cocoa NSStatusBar/pystray cannot run in a background thread alongside Tkinter.
        if IS_MAC or pystray is None:
            return

        size = 64
        image = Image.new("RGBA", (size, size), (30, 30, 30, 255))
        draw = ImageDraw.Draw(image)
        draw.ellipse((6, 6, size - 6, size - 6), fill=(13, 110, 253, 255))
        draw.text((18, 16), "AI", fill=(255, 255, 255, 255))

        menu = pystray.Menu(
            pystray.MenuItem("Clipboard AI Assistant", None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Settings...", lambda: self._ui(self.open_settings)
            ),
            pystray.MenuItem(
                "Active",
                self._toggle_active,
                checked=lambda item: self.is_active,
            ),
            pystray.MenuItem(
                "Capture Screen (Vision Now)",
                lambda: self._ui(self.process_screen_vision),
            ),
            pystray.MenuItem(
                "Test Overlay", lambda: self._ui(self._test_overlay)
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", self.exit_app),
        )

        self.tray_icon = pystray.Icon(
            "ClipboardAIAssistant",
            image,
            "Clipboard AI Assistant (Active)",
            menu,
        )
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def _toggle_active(self, icon, item):
        self.is_active = not self.is_active
        title = (
            "Clipboard AI Assistant (Active)"
            if self.is_active
            else "Clipboard AI Assistant (PAUSED)"
        )
        if self.tray_icon:
            self.tray_icon.title = title
        status_msg = "Assistant Active" if self.is_active else "Assistant Paused"
        self._ui(
            lambda: self.hud.show_message(
                status_msg, auto_hide=True, duration=2.0
            )
        )

    def _test_overlay(self):
        self.hud.show_message(
            "Test: HUD Overlay is working properly! (4s auto-hide)",
            auto_hide=True,
            duration=4.0,
        )

    def open_settings(self):
        SettingsDialog(
            self.root, self.config, self.key_pool, self._on_settings_saved
        )

    def _on_settings_saved(self, new_config):
        self.config = new_config
        self.key_pool.set_keys(extract_keys_from_config(new_config))
        self._setup_hotkeys()
        total_k = len(self.key_pool.get_all_keys())
        self.hud.show_message(
            f"Settings updated ({total_k} keys in pool)!",
            auto_hide=True,
            duration=2.5,
        )

    def exit_app(self):
        try:
            if self.hotkey_handle and win_keyboard:
                win_keyboard.remove_hotkey(self.hotkey_handle)
            if self.pynput_listener is not None:
                self.pynput_listener.stop()
            if self.tray_icon:
                self.tray_icon.stop()
            self._ui(self.root.destroy)
            os._exit(0)
        except Exception:
            pass


def _ensure_single_instance():
    if IS_WIN:
        mutex_name = "ClipboardAIAssistant_SingleInstance_Mutex"
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
        last_error = ctypes.windll.kernel32.GetLastError()
        if last_error == 183:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo(
                "Already Running",
                "Clipboard AI Assistant is already running in your Windows System Tray (bottom-right near clock).",
            )
            sys.exit(0)
        return _mutex

    lock_path = os.path.join(tempfile.gettempdir(), "clipboard_ai_assistant.lock")
    lock_file = open(lock_path, "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            "Already Running",
            "Clipboard AI Assistant is already running in the background.",
        )
        sys.exit(0)
    return lock_file


if __name__ == "__main__":
    _instance_lock = _ensure_single_instance()
    open_settings_flag = "--settings" in sys.argv
    app = ClipboardAIAssistant(force_settings=open_settings_flag)
    app.start()
