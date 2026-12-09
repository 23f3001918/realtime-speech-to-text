# 🎙️ Realtime Speech-to-Text (Hindi + English)

A web application that transcribes speech **in real time** while you talk, including **code-mixed Hindi and English (Hinglish)**. It saves every transcription to **PostgreSQL** and lets you manage them from a history dashboard with full **CRUD** and **text-to-speech** playback.

It supports two speech engines, switchable with one environment variable:

- **Whisper (self-hosted, open source)** through [`faster-whisper`](https://github.com/SYSTRAN/faster-whisper), running entirely on your own server
- **Gemini Live API** (`gemini-3.5-transcribe-live`), for low-latency streaming with very little server memory

> 🔗 **Live demo:** _add your deployed link here_
> 📸 **Screenshot / demo GIF:** _add here_

---

## ✨ Features

| Feature | Details |
|---|---|
| 🎤 **Live transcription** | Speak into the browser mic and watch draft text update while you talk |
| 🌐 **Multilingual / Hinglish** | Automatic language detection; Whisper is guided toward romanized Hinglish with a configurable prompt |
| 🔁 **Two STT providers** | `STT_PROVIDER=whisper` (self-hosted) or `STT_PROVIDER=gemini` (Gemini Live API) |
| 💾 **Persistent history** | Each finished recording is saved to PostgreSQL automatically |
| 📝 **CRUD dashboard** | View, search, edit title/text, and delete saved transcriptions |
| 🔊 **Text-to-Speech** | Play any saved transcription aloud; picks a Hindi voice for Devanagari text, otherwise an Indian-English voice |
| ⚡ **Sliding-window drafts** | Finished speech is locked in, so live drafts stay fast during long recordings |
| 🩺 **Health check** | `/api/health` reports database status (returns `503` if the DB is down) |
| ✅ **Tested** | pytest suite covering the CRUD API and the Gemini streaming service |

---

## 🏗️ Architecture

```mermaid
flowchart LR
    A[🎤 Browser mic] --> B[AudioWorklet<br/>downsample to 16 kHz]
    B -- WebSocket<br/>/ws/transcribe --> C[FastAPI backend]
    C --> D{STT_PROVIDER}
    D -- whisper --> E[faster-whisper<br/>self-hosted]
    D -- gemini --> F[Gemini Live API<br/>PCM16 stream]
    E --> C
    F --> C
    C -- partial / final text --> A
    C -- save on stop --> G[(PostgreSQL)]
    H[History dashboard] -- REST /api/transcriptions --> C
```

**How a recording flows:**

1. The browser captures microphone audio with an **AudioWorklet**, downsamples it to **16 kHz mono Float32**, and streams it over a **WebSocket**.
2. The backend sends it to the selected engine:
   - **Whisper:** every 3 seconds it transcribes the not-yet-finalized audio. Once that buffer passes 20 seconds, segments that ended more than 5 seconds ago are **committed** and their audio is dropped, so each draft only re-processes a short window.
   - **Gemini:** audio is converted to **16-bit PCM** and streamed to the Gemini Live API. Interim and finalized transcriptions are forwarded to the browser as they arrive. **The API key never leaves the server.**
3. When you press **Stop**, the final transcript is produced, saved to PostgreSQL, and the dashboard refreshes.

---

## 🧰 Tech Stack

| Layer | Technology |
|---|---|
| Backend | Python, FastAPI, Uvicorn, WebSockets |
| Database | PostgreSQL, SQLAlchemy 2.0, psycopg 3 |
| Speech-to-Text | faster-whisper (open source) / Google Gemini Live API (`google-genai`) |
| Text-to-Speech | Browser Web Speech API (`speechSynthesis`) |
| Frontend | HTML, CSS, vanilla JavaScript, AudioWorklet |
| Testing | pytest, FastAPI TestClient |

---

## 📁 Project Structure

```
realtime-speech-to-text/
├── app/
│   ├── main.py                      # FastAPI app, DB table creation, static files
│   ├── config.py                    # Settings loaded from .env
│   ├── database.py                  # SQLAlchemy engine & session
│   ├── models.py                    # Transcription table
│   ├── schemas.py                   # Pydantic request/response models
│   ├── resources/
│   │   └── routes.py                # REST + WebSocket routes, Whisper sliding window
│   ├── service/
│   │   ├── speech_service.py        # Whisper model loading & transcription
│   │   ├── gemini_live_service.py   # Gemini Live streaming provider
│   │   └── transcription_service.py # CRUD & search logic
│   └── static/
│       ├── index.html               # UI: recorder + history dashboard
│       ├── app.js                   # Mic capture, WebSocket, CRUD, TTS
│       ├── audio-processor.js       # AudioWorklet processor
│       └── style.css
├── tests/
│   ├── test_transcriptions.py       # CRUD API tests
│   └── test_gemini_live_service.py  # Gemini streaming tests (mocked)
├── requirements.txt
├── requirements-dev.txt
├── .env.example
└── README.md
```

---

## 🚀 Run Locally

### Prerequisites

- Python **3.10+**
- PostgreSQL **14+**
- A microphone and a modern browser (Chrome or Edge recommended)
- _(Optional)_ A Gemini API key from [Google AI Studio](https://aistudio.google.com/) if you want to use the Gemini provider

### 1. Clone the repository

```bash
git clone https://github.com/23f3001918/realtime-speech-to-text.git
cd realtime-speech-to-text
```

### 2. Create the database

In PostgreSQL (psql or pgAdmin):

```sql
CREATE DATABASE speech_to_text;
```

### 3. Configure environment variables

```bash
# Windows
copy .env.example .env
# macOS / Linux
cp .env.example .env
```

Open `.env` and set at least `POSTGRES_PASSWORD`. To use Gemini, also set `STT_PROVIDER=gemini` and `GEMINI_API_KEY`.

### 4. Create a virtual environment and install dependencies

**Windows (PowerShell):**
```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 5. Start the server

```bash
python -m uvicorn app.main:app --reload
```

Open **http://127.0.0.1:8000** and allow microphone access.
Interactive API docs: **http://127.0.0.1:8000/docs**

> ℹ️ With the Whisper provider, the model downloads automatically the first time you record, so the first transcription takes longer.

---

## ⚙️ Environment Variables

| Variable | Default | Description |
|---|---|---|
| `POSTGRES_USER` | `postgres` | Database user |
| `POSTGRES_PASSWORD` | `postgres` | Database password |
| `POSTGRES_HOST` | `localhost` | Database host |
| `POSTGRES_PORT` | `5432` | Database port |
| `POSTGRES_DB` | `speech_to_text` | Database name |
| `DATABASE_URL` | _(unset)_ | Full connection URL; overrides the `POSTGRES_*` values (useful for cloud databases) |
| `STT_PROVIDER` | `whisper` | `whisper` or `gemini` |
| `WHISPER_MODEL` | `small` | Whisper model size (`tiny`, `base`, `small`, `medium`) |
| `WHISPER_DEVICE` | `cpu` | `cpu` or `cuda` |
| `WHISPER_COMPUTE_TYPE` | `int8` | Quantization type for faster-whisper |
| `WHISPER_INITIAL_PROMPT` | Hinglish sample sentence | Biases Whisper toward romanized Hinglish output |
| `GEMINI_API_KEY` | _(unset)_ | Required when `STT_PROVIDER=gemini` |
| `GEMINI_MODEL` | `gemini-3.5-transcribe-live` | Gemini Live transcription model |

`DATABASE_URL` format:
```text
postgresql+psycopg://USER:PASSWORD@HOST:5432/DBNAME
```

---

## 🔌 API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/health` | App and database status (`503` if the DB is unavailable) |
| `GET` | `/api/transcriptions?q=&limit=50&offset=0` | List transcriptions, newest first, with optional search and pagination |
| `POST` | `/api/transcriptions` | Create a transcription |
| `GET` | `/api/transcriptions/{id}` | Get one transcription |
| `PUT` | `/api/transcriptions/{id}` | Update title and/or text |
| `DELETE` | `/api/transcriptions/{id}` | Delete a transcription |
| `WS` | `/ws/transcribe` | Stream audio, receive live drafts and the final transcript |

### WebSocket protocol

| Direction | Message | Meaning |
|---|---|---|
| Client → Server | `{"type": "start"}` | Begin a recording |
| Client → Server | _binary_ | Float32 mono audio at 16 kHz |
| Client → Server | `{"type": "stop"}` | Finish and save |
| Server → Client | `{"type": "ready"}` | Ready to receive audio |
| Server → Client | `{"type": "partial", "text": "...", "language": "hi"}` | Live draft |
| Server → Client | `{"type": "final", "id": 12, "text": "...", "language": "hi"}` | Final transcript (saved) |
| Server → Client | `{"type": "error", "message": "..."}` | Something went wrong |

---

## 🧪 Running Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -v
```

The tests use a temporary SQLite database and a mocked Gemini session, so **no PostgreSQL server or API key is needed** to run them.

---

## 🧠 Design Decisions

- **WebSocket for audio, REST for CRUD.** Live transcription needs a persistent two-way connection, with audio going up and text coming down continuously. REST's one-request, one-response model would add too much latency. Dashboard operations are ordinary resource actions, so they use a standard REST API.
- **Sliding-window commits (Whisper).** Re-transcribing the whole recording every few seconds gets slower as the recording grows. Committing finished segments keeps each draft to a short window of audio.
- **Two STT providers.** The assignment favours a self-hosted open-source model, and Whisper covers that. Whisper needs a lot of RAM, though, while free cloud tiers have very little. Gemini Live keeps the deployed version lightweight and gives true streaming output. A single setting switches between them.
- **Server-side Gemini proxy.** The browser only talks to this backend, so the Gemini API key stays private.
- **Browser TTS.** The Web Speech API gives free, instant playback with no extra server load. [Piper](https://github.com/rhasspy/piper) is the open-source server-side option if consistent voices are needed.

---

## ⚠️ Known Limitations

- Whisper on CPU is slower than real time with larger models. Use `tiny`/`base` on weak machines, or switch to Gemini.
- Code-mixed speech may sometimes come out in Devanagari script or as a single language. Accuracy depends on the model and the audio quality.
- Text-to-speech voices depend on the user's browser and operating system.
- Recordings are limited to 30 minutes.
- Database tables are created at startup (`create_all`). A production setup would use Alembic migrations.

## 🛣️ Future Improvements

- Dockerfile and one-click cloud deployment
- Alembic database migrations
- User accounts so each user sees only their own history
- Speaker labels and word-level timestamps
- Export transcriptions as `.txt` / `.srt`

---
