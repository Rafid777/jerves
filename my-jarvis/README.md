# Personal JARVIS

A unified, voice-activated personal AI assistant that works seamlessly across your **Windows laptop** and **Android phone (Xiaomi HyperOS)** using one FastAPI backend, **Gemini Flash** (direct audio input + tool calling for English, Bangla, and Banglish), **SQLite** memory, and **edge-tts** spoken replies.

---

## Architecture

```
┌────────────────────────┐      HTTPS /api/voice, /api/text      ┌────────────────────────────┐
│  Xiaomi HyperOS Phone  │ ────────────────────────────────────► │   FastAPI Server (server/) │
│  PWA (web_client/)     │ ◄──────────────────────────────────── │   • Gemini Flash + Tools   │
└────────────────────────┘       JSON + Base64 MP3 (edge-tts)    │   • SQLite memory & notes  │
                                                                 │   • Bearer Auth + Confirm  │
┌────────────────────────┐      WSS /ws/agent (auto-reconnect)   │   • Optional PWA hosting   │
│  Windows Local Agent   │ ◄──────────────────────────────────── │                            │
│  pc_agent/             │ ────────────────────────────────────► │                            │
│  • Ctrl+Space PTT      │      Action results (ok/message)      └────────────────────────────┘
│  • Safe allowlist only │
└────────────────────────┘
```

### Folder Structure

```text
my-jarvis/
├── server/
│   ├── main.py             # FastAPI app, /api/voice, /api/text, /api/confirm, /ws/agent
│   ├── brain.py            # Gemini Flash integration, Banglish prompt, tool calling
│   ├── memory.py           # SQLite store for chat history, notes, pending confirmations
│   ├── tts.py              # edge-tts helper with auto English/Bangla voice switching
│   ├── config.py           # Environment loader
│   ├── requirements.txt
│   └── .env.example
├── pc_agent/
│   ├── agent.py            # Global Ctrl+Space hotkey, mic capture, API upload, WS listener
│   ├── actions.py          # Allowlisted safe Windows actions (no arbitrary shell commands)
│   ├── requirements.txt
│   └── .env.example
├── web_client/
│   ├── index.html          # Dark-mode JARVIS mobile UI with Push-to-Talk mic button
│   ├── style.css
│   ├── app.js              # MediaRecorder, upload, audio playback, notes, confirmations
│   ├── manifest.json       # PWA manifest
│   ├── sw.js               # Service Worker (app shell cache; never caches /api/*)
│   └── icons/              # 192x192 & 512x512 PWA PNG icons
└── README.md
```

---

## 1. Local Setup & Testing (Windows PowerShell)

### Generate a shared Bearer API Key

```powershell
py -3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Save this token — you'll use the **exact same value** in `server/.env`, `pc_agent/.env`, and the mobile PWA Settings dialog.

### Start the Central Backend (`server/`)

```powershell
cd e:\jerves\my-jarvis\server
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env and set JARVIS_API_KEY and GEMINI_API_KEY
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

- Health check: `http://127.0.0.1:8000/api/health`
- API docs: `http://127.0.0.1:8000/docs`
- Built-in PWA UI (served automatically when `SERVE_WEB_CLIENT=true`): `http://127.0.0.1:8000/`

### Start the Windows Local Agent (`pc_agent/`)

Open a **second** PowerShell window:

```powershell
cd e:\jerves\my-jarvis\pc_agent
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env and set JARVIS_API_KEY (same as server/.env) and JARVIS_SERVER_URL
python agent.py
```

- Hold **`Ctrl+Space`** while speaking, then release to send (set `HOTKEY_MODE=toggle` in `pc_agent/.env` if you prefer tap-to-start / tap-to-stop).
- Test phone-to-laptop actions with commands like:
  - *"Open VS Code on my laptop"*
  - *"Amar projects folder ta khulo laptop e"*
  - *"Open GitHub on my laptop"*
  - *"Ekta note rakho: finish API docs tomorrow"*
  - *"Lock my laptop"* (triggers confirmation flow!)

### Using the PWA Locally on Your Phone

Chrome on Android requires **HTTPS** (or `localhost`) for `MediaRecorder` microphone access. For quick LAN testing before deploying to a VPS, either:
1. Run a temporary tunnel like **Cloudflare Tunnel** (`cloudflared tunnel --url http://localhost:8000`) or **Tailscale Serve** (`tailscale serve https / http://127.0.0.1:8000`), or
2. Deploy `server/` behind HTTPS on a VPS (recommended below).

---

## 2. Security & Allowlist Design

- **Bearer Auth everywhere:** All `/api/*` endpoints (except `/api/health`) and `/ws/agent` validate `JARVIS_API_KEY` using constant-time comparison (`secrets.compare_digest`). If `JARVIS_API_KEY` is missing or left as the placeholder, protected routes return `503`.
- **No arbitrary shell execution:** `pc_agent/actions.py` strictly forbids `shell=True`, `os.system`, and arbitrary command strings. Only allowlisted aliases work:
  - `open_app`: `vscode`, `chrome`, `edge`, `notepad`, `calculator`, `explorer`, `terminal`, `powershell`, `spotify`, `discord`, `settings`
  - `open_folder`: `home`, `desktop`, `documents`, `downloads`, `pictures`, `music`, `videos`, `projects`, `notes` (override paths with `JARVIS_PROJECTS_DIR` / `JARVIS_NOTES_DIR` in `pc_agent/.env`)
  - `open_url`: `http://`/`https://` URLs + shortcuts (`youtube`, `github`, `gmail`, `google`, `chatgpt`, `gemini`, `whatsapp`, `calendar`). Set `JARVIS_ALLOWED_DOMAINS` to lock down allowed domains strictly.
  - `create_note`: strictly sandboxed to `JarvisNotes/` with path traversal checks.
- **Confirmation gate for destructive actions:** `lock_pc`, `sleep_pc`, `restart_pc`, `shutdown_pc`, and `delete_note` never run immediately. The server stores a single-use pending confirmation (expires after 90s). You can approve via voice (*"yes confirm"*) or the **Confirm** banner button in the PWA. `pc_agent/actions.py` also refuses to execute power actions unless `confirmed=true`.

---

## 3. Deploying `server/` Behind HTTPS/WSS on a VPS

1. Copy `my-jarvis/server` and `my-jarvis/web_client` to your Linux VPS (e.g. `/opt/my-jarvis`).
2. Create a Python venv, install `server/requirements.txt`, and populate `server/.env` (set `CORS_ORIGINS` to your domain if hosting `web_client` separately).
3. Run FastAPI with systemd (example `/etc/systemd/system/jarvis.service`):

```ini
[Unit]
Description=Personal JARVIS Backend
After=network.target

[Service]
WorkingDirectory=/opt/my-jarvis/server
ExecStart=/opt/my-jarvis/server/.venv/bin/uvicorn main:app --host 127.0.0.1 --port 8000
Restart=always
RestartSec=3
EnvironmentFile=/opt/my-jarvis/server/.env

[Install]
WantedBy=multi-user.target
```

4. Reverse-proxy with **Caddy** (automatic Let's Encrypt HTTPS + WSS support out of the box):

```caddyfile
jarvis.yourdomain.com {
    reverse_proxy 127.0.0.1:8000
}
```

5. Update `pc_agent/.env` on your Windows laptop:

```env
JARVIS_SERVER_URL=https://jarvis.yourdomain.com
```
(`wss://jarvis.yourdomain.com/ws/agent` is derived automatically.)

---

## 4. Xiaomi HyperOS Setup Tips

1. **Install as Home Screen App:**
   - Open `https://jarvis.yourdomain.com` in **Chrome** on HyperOS.
   - Tap `⋮` → **Add to Home screen** / **Install app** (creates a standalone full-screen JARVIS icon).
   - Tap Settings (gear icon), paste your `JARVIS_API_KEY`, and tap **Save & Connect**.
2. **Disable Battery Restrictions (prevents HyperOS from killing the PWA / Chrome mic session):**
   - Go to **Settings → Apps → Manage apps → Chrome** (and the installed JARVIS shortcut if listed separately).
   - Tap **Battery saver** → select **No restrictions**.
   - Enable **Autostart** (if shown) and allow **Microphone** permission ("While using the app").
3. **Optional — Lock in Recents:**
   - Open Recent Apps, long-press the **JARVIS** card, and tap the **Lock** icon so HyperOS doesn't purge it when clearing RAM.
4. **Windows Auto-Start Tip:**
   - Press `Win+R` → type `shell:startup` → add a shortcut or `.bat` script running `pythonw.exe agent.py` (or a small launcher with your venv's `pythonw.exe`) so your laptop connects automatically on login.

---

## 5. Voice & Model Customization

- **Gemini model:** Defaults to `gemini-3.8-flash` in `server/.env`. Override `GEMINI_MODEL` if your Google AI Studio key targets a different Flash model (e.g., `gemini-2.5-flash` or `gemini-3.5-flash`).
- **Bangla & Banglish voices (`edge-tts`):**
  - `TTS_VOICE_EN=en-US-AndrewMultilingualNeural` (handles English & Romanized Banglish smoothly)
  - `TTS_VOICE_BN=bn-BD-PradeepNeural` (Bangla script auto-detection; female alternative: `bn-BD-NabanitaNeural`)
  - List all voices anytime with `edge-tts --list-voices`.
