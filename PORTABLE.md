# Aries Portable — SSD edition (0.10.0)

Aries is a **PC app only**. There is no Aries website. Aries is
**private to Epsilon, never commercial**, and is transferred to
another person only by Epsilon (transfer code). Each person gets
their own account and only their own data; Epsilon's account needs
Epsilon's own password / Face ID / Voice ID.

Portable mode lets Aries **live on your SSD** and travel PC to PC:
plug the SSD into any Windows PC, run Aries from it, and your
accounts, memories, chats, faces, settings and engine choice are
all there. You decide per PC: run portable from the SSD, or install
on that PC (data then lives on that PC in `~/.aries`).

---

## How portable works (plain words)

Aries keeps everything in one **data folder**:

| Mode | Data folder |
|---|---|
| Portable (SSD) | `AriesData\` inside the Aries folder on the SSD |
| Installed (one PC) | `C:\Users\<you>\.aries\` |

Portable turns on when **either** of these is true:

1. The launcher `portable\Aries-Portable.bat` is used (it sets
   `ARIES_HOME` to the `AriesData` folder beside the app), **or**
2. A file named `ARIES-PORTABLE` sits in the Aries folder root
   (copy it from `portable\ARIES-PORTABLE`).

Inside `AriesData` you will see: `aries.db` (accounts, chats,
memories, tasks), `faces\` (Face ID), `engine.json` (cloud/local
model choice), `local.json`, `pc-policy.json`, `pc-audit.jsonl`.
Back up the whole `AriesData` folder and you have backed up Aries.

> **Protect the SSD.** Whoever holds the drive holds the data.
> Passwords are hashed and Face/Voice ID still gate sign-in, but
> treat the drive like your phone: keep it with you, and consider
> BitLocker / a password on the drive. If you keep an API key in
> `AriesData\.env` (optional, below), that key travels too — only
> do that on a drive you protect.

## Put Aries on the SSD (once)

1. Plug in the SSD. Make a folder on it, e.g. `E:\Aries`.
2. Copy/clone the Aries app into that folder (see *Test it now*
   below for the clone command), **or** copy an existing installed
   Aries folder there.
3. Copy `portable\ARIES-PORTABLE` into `E:\Aries\` (the root, beside
   `aries\` and `production\`).
4. Optional — bring your existing data: copy the contents of
   `C:\Users\<you>\.aries\` into `E:\Aries\AriesData\`.
5. On any PC: plug in the SSD, open `E:\Aries\portable\`, double-click
   **`Aries-Portable.bat`**. Aries runs from the SSD; nothing is
   installed on that PC and no data is left behind in `~/.aries`.

To install on one PC instead: run Aries **without** the marker file
and without the portable launcher — data then lives in `~/.aries`
on that PC only. Same app, your choice per PC.

## Local LLMs — Ollama / LM Studio / llama.cpp (future downloads)

Aries can think with a model **downloaded on the PC** instead of
the cloud. No key, works offline, private. Pick in
**Settings → Engine**, or set environment variables:

| Provider | Default address | Notes |
|---|---|---|
| NVIDIA (cloud, default) | `https://integrate.api.nvidia.com/v1` | Needs `NVIDIA_API_KEY` |
| Ollama | `http://127.0.0.1:11434/v1` | `ollama pull <model>` first |
| LM Studio | `http://127.0.0.1:1234/v1` | Load a model, start the local server |
| llama.cpp | `http://127.0.0.1:8080/v1` | `llama-server -m <model.gguf>` |
| Custom | you set it | Any OpenAI-compatible endpoint |

Environment overrides (all optional):
`ARIES_LLM_PROVIDER` (`nvidia|ollama|lmstudio|llamacpp|custom`),
`ARIES_LLM_MODEL`, `ARIES_LLM_BASE_URL`, `ARIES_LLM_API_KEY`
(only if your local server asks for one).

- `GET /api/llm/status` — provider, address, model, whether it is
  answering, and the models it has downloaded. Never shows keys.
- `POST /api/llm/config` (admin) — switch provider/model; saved to
  `AriesData\engine.json`, so the choice travels on the SSD. On a
  new PC the local model itself must exist there (download it in
  Ollama/LM Studio on that PC, or keep models on the SSD too —
  e.g. Ollama: set `OLLAMA_MODELS` to a folder on the SSD).
- If the local model is not running, Aries says so plainly
  ("Ollama is not answering … is it running on this PC?") instead
  of failing silently. Switch back to NVIDIA any time in Settings.

Suggested first local model on a 16 GB RAM ThinkPad: a 7–8B model
at Q4 (about 5 GB) — fast enough, good quality. Bigger models need
more RAM and will feel slow on CPU.

## Keys (cloud engine)

- Installed mode: key in Windows Credential Manager (Settings) or
  the `NVIDIA_API_KEY` user environment variable. Per PC.
- Portable mode: either enter the key per PC as above, **or** put
  `NVIDIA_API_KEY=...` in `AriesData\.env` so it travels on the
  SSD. Only on a protected drive (see warning above). Never put a
  key in code, GitHub, or chat.

## Test it now — Kelfy's ThinkPad (Windows)

You need: Python 3.11+ (python.org, tick "Add to PATH"), Node.js
LTS (nodejs.org), Git (git-scm.com). Then, in PowerShell:

```powershell
# 1. Get Aries (onto the SSD, or Desktop to try first)
git clone https://github.com/Epsilon-Odinson/Aries.git E:\Aries
cd E:\Aries

# 2. Python parts
py -m pip install -r requirements.txt

# 3. Build the app screen once
cd production\web
npm install
npm run build
cd ..\..
Copy-Item -Recurse -Force production\web\dist production\server\static

# 4. Make it portable + run it
Copy-Item portable\ARIES-PORTABLE .\ARIES-PORTABLE
.\portable\Aries-Portable.bat
```

The launcher prints `ARIES_SERVICE_PORT=<port>`; with the source
run it listens on a free port — for a fixed test address run
instead:

```powershell
$env:ARIES_HOME = "E:\Aries\AriesData"
py -m aries.service --port 8765
```

Then open **http://127.0.0.1:8765** in the browser (this is the PC
app's own local screen, not a website — it only exists on this PC
while Aries runs). Check `http://127.0.0.1:8765/api/health` shows
`"portable": true`. Create your account (first account on a fresh
data folder is yours; later accounts need the transfer code),
enrol Face ID / Voice ID in Settings, say "Switch to Horus",
clap twice to wake.

January proper: resume the server, paste the Neon `DATABASE_URL`,
set `ARIES_TRANSFER_CODE`, rebuild the desktop installer with the
0.10.0 bundle — then the SSD copy is double-click, no Python needed.
