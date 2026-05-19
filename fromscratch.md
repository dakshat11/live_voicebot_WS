# 🎙️ S2S Voicebot — Complete Learning Guide v2
> You know STT, TTS, LangChain, LangGraph. You've never written WebSockets.  
> This guide teaches everything in order — concept first, code second.  
> Every major decision is explained: what we chose, why, and when you'd choose differently.

---

## Table of Contents

1. [How OpenAI Realtime API Actually Works](#1-how-openai-realtime-api-actually-works)
2. [WebSockets — The Why and the What](#2-websockets--the-why-and-the-what)
3. [Architecture — Every Decision Explained](#3-architecture--every-decision-explained)
4. [Phase 1 — Project Setup](#4-phase-1--project-setup)
5. [Phase 2 — Your First WebSocket Server (Echo)](#5-phase-2--your-first-websocket-server-echo)
6. [Phase 3 — Connect to OpenAI Realtime (Text Mode)](#6-phase-3--connect-to-openai-realtime-text-mode)
7. [Phase 4 — The Double WebSocket Bridge](#7-phase-4--the-double-websocket-bridge)
8. [Phase 5 — Add Audio](#8-phase-5--add-audio)
9. [Phase 6 — LangGraph Agent Layer](#9-phase-6--langgraph-agent-layer)
10. [Phase 7 — Database: SQLite vs PostgreSQL](#10-phase-7--database-sqlite-vs-postgresql)
11. [Phase 8 — Persistent Memory with LangChain](#11-phase-8--persistent-memory-with-langchain)
12. [Wiring Everything Together — Final main.py](#12-wiring-everything-together--final-mainpy)
13. [Debugging Cheatsheet](#13-debugging-cheatsheet)
14. [Build Order Summary](#14-build-order-summary)

---

## 1. How OpenAI Realtime API Actually Works

Before touching code, internalize what makes this API different from everything you've built before.

### What You Know (Classic STT → LLM → TTS Pipeline)

```
Mic → [record audio file]
    → Whisper API (HTTP POST) → transcript text
    → GPT-4o (HTTP POST)     → response text
    → ElevenLabs (HTTP POST) → audio file
    → play audio
```

You've built this. You know LangChain/LangGraph fits perfectly here — it orchestrates each step, gives you observability, lets you add tools between any two steps.

**The problem:** Total latency = STT wait + LLM wait + TTS wait = 3–6 seconds. Feels robotic.

### What Realtime API Does

```
Mic → [stream chunks] → OpenAI Realtime → [stream chunks] → Speaker
               ↑ persistent WebSocket connection ↑
               (STT + LLM + TTS all inside OpenAI)
```

One persistent connection. You stream raw audio IN. OpenAI streams raw audio OUT. STT, LLM, and TTS happen internally — pipelined so the bot starts speaking before it finishes generating. Latency drops to ~300ms.

### The Mental Model Shift: Events, Not Requests

```
HTTP thinking:  I send request → I wait → I get response → done
WS thinking:    Connection is open. Either side sends events any time.
```

Events YOU send to OpenAI:
```
session.update                   → configure voice, instructions, VAD, tools
input_audio_buffer.append        → "here is a 200ms chunk of mic audio"
response.cancel                  → "user interrupted, stop speaking"
conversation.item.create         → "here is the result of a function call"
```

Events OpenAI sends TO YOU:
```
session.created                                        → connected, ready
input_audio_buffer.speech_started                      → VAD: user is speaking
input_audio_buffer.speech_stopped                      → VAD: user stopped
conversation.item.input_audio_transcription.completed  → what the user said (text)
response.audio.delta                                   → audio chunk to play
response.text.delta                                    → text chunk (for display)
response.function_call_arguments.done                  → bot wants to call a tool
response.done                                          → full turn complete
error                                                  → something went wrong
```

---

## 2. WebSockets — The Why and the What

### 🤔 Decision Point: WebSocket vs REST API

**What we chose:** WebSocket for the browser ↔ server connection AND the server ↔ OpenAI connection.

**Why not REST (HTTP)?**

REST is request-response. You send one request, you get one response, connection closes. This breaks down for voice in three ways:

1. **You can't stream audio continuously** — you'd have to send one big file after recording stops. That adds 1–3 seconds of silence before anything happens.
2. **Server can't push to you** — OpenAI generates audio in chunks as it thinks. With REST, you'd have to poll "are you done yet?" every few milliseconds. Wasteful and still slow.
3. **Interruption is impossible** — if the user wants to interrupt the bot mid-sentence, you need an always-open channel to say "stop now." REST has no mechanism for this.

**When would you choose REST instead?**
- Asynchronous use cases: "transcribe this recorded meeting" — no real-time needed
- One-shot voice commands: push a button, record 5 seconds, get a response — latency doesn't matter
- If you were building a batch processing pipeline and didn't care about live conversation feel

**When would you choose SSE (Server-Sent Events) instead?**
- If you only need one-directional streaming (server → client), like streaming LLM text responses in a chat UI
- SSE is simpler than WebSocket and works over plain HTTP
- But for voice: you need bidirectional (audio goes BOTH ways), so SSE doesn't work

**The rule:** If both sides need to talk simultaneously and continuously → WebSocket. Everything else → REST or SSE.

### How WebSocket Works

```
Client → Server:  GET /ws HTTP/1.1
                  Upgrade: websocket        ← "I want to upgrade this connection"

Server → Client:  HTTP/1.1 101 Switching Protocols
                  Upgrade: websocket        ← "Agreed, connection upgraded"

(TCP connection stays open, HTTP is gone, now it's raw WebSocket frames)

Client → Server:  [text or bytes] at any time
Server → Client:  [text or bytes] at any time
... until one side sends a close frame
```

### Three Roles in Our App

```
[Browser]  ←──WS──→  [FastAPI Server]  ←──WS──→  [OpenAI]
  client                server + client              server
```

- **Browser:** WS client (connects to our server)
- **FastAPI:** WS server (accepts browser) + WS client (connects to OpenAI)
- **OpenAI:** WS server (accepts our connection)

Our FastAPI sits in the middle as a **proxy/bridge**. This pattern is also called a "middleware WebSocket" or "WS relay."

### WebSocket Message Types

Two types of messages:
- **Text frames** — JSON strings (events, commands, transcripts, base64-encoded audio for OpenAI)
- **Binary frames** — raw bytes (raw audio between browser and our server)

Why does OpenAI use base64 text instead of binary? Because their protocol is entirely JSON-based. Binary audio must be base64-encoded to fit inside JSON strings.
Why does our browser send raw binary to us? Because it's faster — no encoding overhead for the hot path (streaming mic audio).

---

## 3. Architecture — Every Decision Explained

```
┌──────────────────────────────────────────────────────────────────┐
│  BROWSER                                                         │
│  MediaRecorder → PCM16 audio bytes → WebSocket                  │
│  WebSocket → AudioContext → Speaker                              │
└────────────────────┬─────────────────────────────────────────────┘
                     │ ws://localhost:8000/ws/voice/{session_id}
                     │ binary: raw PCM16 audio
                     │ text: JSON control events
┌────────────────────▼─────────────────────────────────────────────┐
│  FASTAPI BACKEND                                                  │
│                                                                   │
│  ┌──────────────────────────────────────────────────────────┐    │
│  │  WebSocket Bridge  (app/api/v1/websocket.py)             │    │
│  │  - Accept browser WS connection                          │    │
│  │  - Open WS to OpenAI Realtime                            │    │
│  │  - asyncio.gather: two concurrent forwarding loops       │    │
│  │  - On function_call event → invoke LangGraph agent       │    │
│  └──────────────────────┬───────────────────────────────────┘    │
│                         │ function call fired                     │
│  ┌──────────────────────▼───────────────────────────────────┐    │
│  │  LangGraph Agent  (app/services/agent.py)                │    │
│  │  - StateGraph with nodes per tool                        │    │
│  │  - Routing logic                                         │    │
│  │  - Tool execution (DB lookups, API calls, etc.)          │    │
│  │  - Returns result → back to bridge → back to OpenAI      │    │
│  └──────────────────────┬───────────────────────────────────┘    │
│                         │                                         │
│  ┌──────────────────────▼───────────────────────────────────┐    │
│  │  Database Layer  (app/db/)                               │    │
│  │  SQLite (demo) / PostgreSQL (production)                 │    │
│  │  - sessions table                                        │    │
│  │  - conversation_turns table                              │    │
│  └──────────────────────────────────────────────────────────┘    │
└────────────────────┬─────────────────────────────────────────────┘
                     │ wss://api.openai.com/v1/realtime
                     │ text: JSON events (audio as base64)
┌────────────────────▼─────────────────────────────────────────────┐
│  OPENAI REALTIME API                                              │
│  Built-in: VAD + Whisper STT + GPT-4o-mini + TTS                 │
└──────────────────────────────────────────────────────────────────┘
```

### 🤔 Decision Point: Monolith vs Microservices

**What we chose:** Single FastAPI app — everything in one process.

**Why not microservices** (separate service for bridge, agent, DB)?
- For a demo: massive overkill. Network hops between services add latency.
- WebSocket state (the open connection to OpenAI) lives in memory — hard to share across services.
- You'd need a message broker (Redis pub/sub, Kafka) to pass audio chunks between services. That's a production-scale problem.

**When would you go microservices?**
- 1000+ concurrent sessions (one process can't handle it)
- Agent logic is complex enough to warrant its own deployment and scaling
- You need to swap out the agent without redeploying the bridge

**The rule:** Start monolith, extract services when a specific component becomes the bottleneck.

### 🤔 Decision Point: Where LangGraph Fits (vs Doesn't)

**What we chose:** LangGraph handles ONLY the tool execution layer — it runs when OpenAI fires a function call event.

**Why not LangGraph for the whole pipeline?**

```
WRONG mental model:
LangGraph orchestrates: STT node → LLM node → TTS node → play audio

CORRECT mental model:
OpenAI handles: STT + LLM + TTS (internally, we can't touch it)
LangGraph handles: what happens when the LLM decides to call a tool
```

LangGraph was designed for pipelines where YOU control each step. With Realtime API, steps 1-3 are inside OpenAI's black box. Putting LangGraph around the whole thing adds latency and complexity with zero benefit.

**But LangGraph IS valuable for:**
- Routing between tools based on intent
- Multi-step tool chains (check_order → check_eligibility → process_refund)
- State management across a complex agent workflow
- LangSmith tracing — you can see exactly what the agent decided and why

**When would you use LangGraph for the full pipeline instead?**
- If you switched to the classic pipeline (Whisper + GPT + ElevenLabs separately)
- If you needed full control over each step (custom STT, fine-tuned LLM, custom TTS)
- If OpenAI Realtime API didn't exist or wasn't suitable

---

## 4. Phase 1 — Project Setup

### Folder Structure to Create

```
Live_Voice_chat/
├── app/
│   ├── api/v1/
│   │   ├── __init__.py
│   │   ├── websocket.py       ← WS endpoints + bridge logic
│   │   └── sessions.py        ← REST: view/delete sessions
│   ├── core/
│   │   ├── __init__.py
│   │   └── config.py          ← Settings
│   ├── db/
│   │   ├── __init__.py
│   │   ├── database.py        ← Engine + session factory
│   │   └── models.py          ← Table definitions
│   ├── services/
│   │   ├── __init__.py
│   │   ├── realtime_bridge.py ← OpenAI WS client
│   │   ├── agent.py           ← LangGraph agent
│   │   └── memory.py          ← LangChain memory helpers
│   └── schemas/
│       ├── __init__.py
│       └── events.py          ← Pydantic models for WS events
├── frontend/
│   ├── index.html             ← demo UI (AI-generated later)
│   └── test.html              ← simple test page
├── tests/
│   ├── test_openai_connection.py
│   ├── test_audio_bridge.py
│   └── test_agent.py
├── main.py
├── .env
└── pyproject.toml
```

Run in terminal from `E:\Live_Voice_chat`:

```bash
# Windows
mkdir app\api\v1 app\core app\db app\services app\schemas frontend tests
type nul > app\__init__.py
type nul > app\api\__init__.py
type nul > app\api\v1\__init__.py
type nul > app\core\__init__.py
type nul > app\db\__init__.py
type nul > app\services\__init__.py
type nul > app\schemas\__init__.py
```

### Install Dependencies

```bash
uv add fastapi "uvicorn[standard]" websockets "openai>=1.50.0" \
       python-dotenv pydantic-settings \
       sqlalchemy aiosqlite asyncpg \
       langgraph langchain langchain-openai langchain-community \
       alembic
```

### `.env`

```env
# OpenAI
OPENAI_API_KEY=sk-your-key-here
OPENAI_REALTIME_MODEL=gpt-4o-mini-realtime-preview-2024-12-17

# App
APP_PORT=8000
DEBUG=true

# Database — swap the URL to switch between SQLite and PostgreSQL
# SQLite (demo):
DATABASE_URL=sqlite+aiosqlite:///./voicebot.db
# PostgreSQL (production) — uncomment when ready:
# DATABASE_URL=postgresql+asyncpg://user:password@localhost:5432/voicebot

# Bot persona
VOICE=alloy
BOT_NAME=Priya
COMPANY_NAME=DemoTech
```

### `app/core/config.py`

```python
from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache


class Settings(BaseSettings):
    # OpenAI
    openai_api_key: str
    openai_realtime_model: str = "gpt-4o-mini-realtime-preview-2024-12-17"

    # App
    app_port: int = 8000
    debug: bool = False

    # Database
    database_url: str = "sqlite+aiosqlite:///./voicebot.db"

    # Bot
    voice: str = "alloy"
    bot_name: str = "Priya"
    company_name: str = "DemoTech"

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False)


@lru_cache()
def get_settings() -> Settings:
    return Settings()
```

> **💡 Why `lru_cache`?** Settings are read from `.env` once and cached in memory. Without this, Python would re-read the `.env` file on every function call that imports `get_settings()`. In production, use a secrets manager (AWS Secrets Manager, Azure Key Vault) — swap only this function.

### Basic `main.py` to verify setup

```python
from fastapi import FastAPI
from app.core.config import get_settings

settings = get_settings()
app = FastAPI(title="Voicebot")

@app.get("/health")
async def health():
    return {"status": "ok", "model": settings.openai_realtime_model}
```

```bash
uvicorn main:app --reload --port 8000
# Open: http://localhost:8000/health
```

✅ See `{"status": "ok", ...}` → Phase 1 complete.

---

## 5. Phase 2 — Your First WebSocket Server (Echo)

**Goal:** Learn WebSockets in isolation. No OpenAI. Just: browser sends text → server echoes back.

### The Simplest WebSocket Handler

```python
from fastapi import WebSocket

@app.websocket("/ws/test")
async def websocket_test(websocket: WebSocket):
    await websocket.accept()    # like answering a phone call — MUST do this first
    while True:
        data = await websocket.receive_text()  # blocks until message arrives
        await websocket.send_text(f"Echo: {data}")  # send back
```

Three rules you must always follow:
1. **`await websocket.accept()`** — mandatory before anything else
2. **`try/except WebSocketDisconnect`** — always catch this or your server crashes on disconnect
3. **`finally: cleanup`** — always clean up resources when done

### Create `app/api/v1/websocket.py`

```python
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import json

router = APIRouter()


@router.websocket("/ws/test")
async def websocket_echo(websocket: WebSocket):
    await websocket.accept()
    print("Client connected")

    try:
        while True:
            message = await websocket.receive_text()
            print(f"Received: {message}")
            await websocket.send_text(json.dumps({"echo": message}))

    except WebSocketDisconnect:
        print("Client disconnected")
```

### Update `main.py`

```python
from fastapi import FastAPI
from app.core.config import get_settings
from app.api.v1.websocket import router as ws_router

settings = get_settings()
app = FastAPI(title="Voicebot")
app.include_router(ws_router)

@app.get("/health")
async def health():
    return {"status": "ok"}
```

### Create `frontend/test.html`

```html
<!DOCTYPE html>
<html>
<head><title>WS Echo Test</title></head>
<body>
  <input id="msg" placeholder="Type something..." />
  <button onclick="send()">Send</button>
  <div id="output"></div>

  <script>
    // ws:// for local, wss:// for production (like https vs http)
    const ws = new WebSocket("ws://localhost:8000/ws/test");

    ws.onopen    = () => log("✅ Connected");
    ws.onclose   = () => log("❌ Disconnected");
    ws.onerror   = (e) => log("Error: " + e);
    ws.onmessage = (e) => log("Server: " + e.data);

    function send() {
      const msg = document.getElementById("msg").value;
      ws.send(msg);
      log("You: " + msg);
    }
    function log(t) {
      document.getElementById("output").innerHTML += `<p>${t}</p>`;
    }
  </script>
</body>
</html>
```

Double-click `test.html`, type something, click Send.

✅ You see `Server: {"echo": "hello"}` → WebSocket fundamentals learned.

---

## 6. Phase 3 — Connect to OpenAI Realtime (Text Mode)

**Goal:** Your FastAPI acts as a WebSocket CLIENT connecting to OpenAI. Text only — master this before adding audio complexity.

### 🤔 Decision Point: Text Mode Before Audio Mode

**Why start with text?**
- Same event-driven protocol, same session lifecycle, same `asyncio.gather` pattern
- Audio format errors (wrong sample rate, wrong encoding) create silent failures — impossible to debug if you're also learning WebSockets at the same time
- Text responses are immediately visible in your terminal — fast feedback loop

**Rule:** Always isolate variables when learning. One new concept at a time.

### Standalone Test Script (no FastAPI, no browser)

Create `tests/test_openai_connection.py`:

```python
"""
Tests ONLY the OpenAI Realtime connection.
Run: python tests/test_openai_connection.py
"""
import asyncio
import json
import websockets
from app.core.config import get_settings

settings = get_settings()
URL = f"wss://api.openai.com/v1/realtime?model={settings.openai_realtime_model}"


async def test():
    headers = {
        "Authorization": f"Bearer {settings.openai_api_key}",
        "OpenAI-Beta": "realtime=v1",   # required header — tells OpenAI you want Realtime protocol
    }

    async with websockets.connect(URL, extra_headers=headers) as ws:
        print("Connected!")

        # ── 1. session.created arrives automatically on connect ──
        event = json.loads(await ws.recv())
        print(f"Event: {event['type']}")   # session.created

        # ── 2. Configure the session ──
        # You MUST send session.update before any messages.
        # Think of it as "setting up the phone call" before speaking.
        await ws.send(json.dumps({
            "type": "session.update",
            "session": {
                "modalities": ["text"],   # text only for this test
                "instructions": "Be very concise.",
                "temperature": 0.7,
            }
        }))

        event = json.loads(await ws.recv())
        print(f"Event: {event['type']}")   # session.updated

        # ── 3. Send a user message ──
        await ws.send(json.dumps({
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "What is 2 + 2?"}]
            }
        }))

        # ── 4. Ask OpenAI to generate a response ──
        # Without this, OpenAI waits. You control when the bot responds.
        await ws.send(json.dumps({"type": "response.create"}))

        # ── 5. Collect streaming events until response.done ──
        full_text = ""
        while True:
            event = json.loads(await ws.recv())
            etype = event.get("type", "")
            print(f"  → {etype}")

            if etype == "response.text.delta":
                full_text += event.get("delta", "")

            elif etype == "response.done":
                print(f"\nFull response: {full_text}")
                break

            elif etype == "error":
                print(f"ERROR: {event}")
                break


asyncio.run(test())
```

Run: `python tests/test_openai_connection.py`

✅ See `Full response: 2 + 2 = 4` → OpenAI connection works.

**If this fails:** Check your API key and that your OpenAI account has Realtime API access (check platform.openai.com → Usage).

---

## 7. Phase 4 — The Double WebSocket Bridge

**Goal:** Connect browser ↔ FastAPI ↔ OpenAI, all in text mode.

### The Core Problem: Two Concurrent Loops

Your server needs to simultaneously:
1. Listen for messages FROM the browser
2. Listen for events FROM OpenAI

If you do them sequentially (`await browser message` → `await openai event` → repeat), you MISS messages that arrive while you're waiting on the other side.

**Solution: `asyncio.gather()`**

```python
async def loop_a():
    while True:
        msg = await browser_ws.receive_text()
        # forward to openai

async def loop_b():
    while True:
        event = await openai_ws.recv()
        # forward to browser

# Both run concurrently — Python switches between them at every 'await'
await asyncio.gather(loop_a(), loop_b())
```

### 🤔 Decision Point: asyncio vs Threading

**What we chose:** `asyncio` (single-threaded concurrency via event loop).

**Why not `threading`?**
- WebSocket handlers are I/O bound — they spend most time waiting for network data
- `asyncio` handles thousands of concurrent connections efficiently in one thread
- `threading` would work but adds overhead and complexity (locks, race conditions)
- FastAPI is built on asyncio — mixing threads requires careful handling

**When would you use threads?**
- CPU-bound work (audio processing, ML inference) — use `asyncio.run_in_executor()` to offload to a thread pool without blocking the event loop
- Legacy sync libraries that can't be made async

### Add Text Bridge to `app/api/v1/websocket.py`

```python
import asyncio
import json
import websockets as ws_lib
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from app.core.config import get_settings

router = APIRouter()
settings = get_settings()

OPENAI_URL = f"wss://api.openai.com/v1/realtime?model={settings.openai_realtime_model}"
OPENAI_HEADERS = {
    "Authorization": f"Bearer {settings.openai_api_key}",
    "OpenAI-Beta": "realtime=v1",
}


@router.websocket("/ws/chat/{session_id}")
async def text_bridge(websocket: WebSocket, session_id: str):
    """
    TEXT bridge — Browser <-> FastAPI <-> OpenAI.
    Milestone: verify the double-bridge works before adding audio.
    """
    await websocket.accept()
    print(f"[{session_id}] Browser connected")

    # Open our connection to OpenAI (we are the client here)
    openai_ws = await ws_lib.connect(OPENAI_URL, extra_headers=OPENAI_HEADERS)

    # Consume session.created
    await openai_ws.recv()

    # Configure session
    await openai_ws.send(json.dumps({
        "type": "session.update",
        "session": {
            "modalities": ["text"],
            "instructions": "You are a helpful customer support agent. Be concise.",
            "temperature": 0.7,
        }
    }))

    # ── Loop 1: Browser → OpenAI ──────────────────────────────────────────
    async def browser_to_openai():
        try:
            while True:
                raw = await websocket.receive_text()
                msg = json.loads(raw)
                user_text = msg.get("text", "")
                if not user_text:
                    continue

                print(f"[{session_id}] User: {user_text}")

                await openai_ws.send(json.dumps({
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": user_text}]
                    }
                }))
                await openai_ws.send(json.dumps({"type": "response.create"}))

        except WebSocketDisconnect:
            print(f"[{session_id}] Browser disconnected")

    # ── Loop 2: OpenAI → Browser ──────────────────────────────────────────
    async def openai_to_browser():
        try:
            async for raw in openai_ws:
                event = json.loads(raw)
                etype = event.get("type", "")

                if etype == "response.text.delta":
                    await websocket.send_text(json.dumps({
                        "type": "text_delta",
                        "text": event.get("delta", "")
                    }))

                elif etype == "response.done":
                    await websocket.send_text(json.dumps({"type": "response_done"}))

                elif etype == "error":
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": event.get("error", {}).get("message", "Unknown")
                    }))

        except Exception as e:
            print(f"[{session_id}] OpenAI error: {e}")

    # ── Run both loops concurrently ───────────────────────────────────────
    try:
        await asyncio.gather(
            browser_to_openai(),
            openai_to_browser(),
            return_exceptions=True  # if one dies, don't crash the other
        )
    finally:
        await openai_ws.close()  # ALWAYS close — leaked connections cost money
        print(f"[{session_id}] Cleaned up")
```

### Update `frontend/test.html` for text chat

```html
<!DOCTYPE html>
<html>
<head><title>Text Chat Test</title></head>
<body>
  <div id="out" style="border:1px solid #ccc;height:300px;overflow-y:scroll;padding:10px"></div>
  <input id="msg" style="width:80%" placeholder="Ask something..." />
  <button onclick="send()">Send</button>

  <script>
    const ws = new WebSocket("ws://localhost:8000/ws/chat/user-001");
    let botText = "";

    ws.onopen  = () => log("system", "Connected!");
    ws.onclose = () => log("system", "Disconnected");

    ws.onmessage = (e) => {
      const msg = JSON.parse(e.data);
      if (msg.type === "text_delta") {
        botText += msg.text;
        updateStreaming(botText);
      } else if (msg.type === "response_done") {
        finalizeBot(botText);
        botText = "";
      } else if (msg.type === "error") {
        log("error", msg.message);
      }
    };

    function send() {
      const text = document.getElementById("msg").value;
      if (!text.trim()) return;
      ws.send(JSON.stringify({ text }));
      log("you", text);
      document.getElementById("msg").value = "";
    }

    function log(role, text) {
      const d = document.getElementById("out");
      d.innerHTML += `<p><b>${role}:</b> ${text}</p>`;
      d.scrollTop = d.scrollHeight;
    }

    function updateStreaming(text) {
      const d = document.getElementById("out");
      let el = d.querySelector(".streaming");
      if (!el) { d.innerHTML += `<p class="streaming"><b>bot:</b> </p>`; el = d.querySelector(".streaming"); }
      el.innerHTML = `<b>bot:</b> ${text}`;
    }

    function finalizeBot(text) {
      const d = document.getElementById("out");
      const el = d.querySelector(".streaming");
      if (el) el.classList.remove("streaming");
    }
  </script>
</body>
</html>
```

✅ Open HTML, type a question, see streaming response → Phase 4 complete.

---

## 8. Phase 5 — Add Audio

**Goal:** Switch from text to audio. Browser mic → OpenAI → audio response → browser speaker.

### 🤔 Decision Point: Server VAD vs Manual Turn Detection

**What we chose:** `server_vad` — OpenAI detects when the user stops speaking.

**Options:**
- **`server_vad`** (our choice): OpenAI listens to your audio stream and auto-detects speech start/stop. You just stream audio continuously and OpenAI handles the rest. Lowest latency, least code.
- **`disabled` (manual)**: You decide when the user's turn ends by sending `input_audio_buffer.commit`. Useful when you want push-to-talk (press a button to speak), or when background noise causes false VAD triggers.

**When would you choose manual?**
- Noisy environments (call centers, public spaces)
- Push-to-talk UX requirement
- You're getting false positives (bot keeps interrupting itself)

**VAD threshold tuning:**
```python
"turn_detection": {
    "type": "server_vad",
    "threshold": 0.5,            # 0.0-1.0. Higher = less sensitive (better for noisy rooms)
    "silence_duration_ms": 600,  # how long of silence before turn ends
    "prefix_padding_ms": 300,    # audio captured before speech starts (catches first syllable)
}
```

### Audio Format — The Most Common Source of Bugs

OpenAI Realtime ONLY accepts:
- **PCM16** — raw uncompressed signed 16-bit integers (not WAV, not MP3, not Opus)
- **24000 Hz** sample rate
- **Mono** (1 channel)
- **Base64 encoded** when sent inside JSON

Browser mic records at 44100Hz stereo by default. Your frontend MUST resample and convert. This is why "bot never responds to audio" is the #1 bug — wrong format.

### Create `app/services/realtime_bridge.py`

```python
import json
import base64
import websockets
from app.core.config import get_settings

settings = get_settings()
OPENAI_URL = f"wss://api.openai.com/v1/realtime?model={settings.openai_realtime_model}"


class RealtimeBridge:
    """
    Manages our WebSocket connection to OpenAI Realtime API.
    One instance = one user session.

    Separation of concerns:
    - Bridge knows about OpenAI's protocol (events, audio encoding)
    - Bridge does NOT know about our DB, our agent, or our business logic
    - The WebSocket endpoint (websocket.py) uses the bridge and adds business logic
    """

    def __init__(self, session_id: str, system_prompt: str, tools: list = None):
        self.session_id = session_id
        self.system_prompt = system_prompt
        self.tools = tools or []
        self._ws = None

    async def connect(self):
        headers = {
            "Authorization": f"Bearer {settings.openai_api_key}",
            "OpenAI-Beta": "realtime=v1",
        }
        self._ws = await websockets.connect(OPENAI_URL, extra_headers=headers)
        await self._ws.recv()  # consume session.created

        session_config = {
            "type": "session.update",
            "session": {
                "modalities": ["audio", "text"],
                "instructions": self.system_prompt,
                "voice": settings.voice,
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_transcription": {"model": "whisper-1"},
                "turn_detection": {
                    "type": "server_vad",
                    "threshold": 0.5,
                    "silence_duration_ms": 600,
                    "prefix_padding_ms": 300,
                },
                "temperature": 0.7,
            }
        }

        # Attach tools if provided (LangGraph agent functions)
        if self.tools:
            session_config["session"]["tools"] = self.tools
            session_config["session"]["tool_choice"] = "auto"

        await self._ws.send(json.dumps(session_config))
        print(f"[{self.session_id}] Bridge connected, tools: {[t['name'] for t in self.tools]}")

    async def send_audio_chunk(self, audio_bytes: bytes):
        """Stream a raw PCM16 audio chunk to OpenAI."""
        await self._ws.send(json.dumps({
            "type": "input_audio_buffer.append",
            "audio": base64.b64encode(audio_bytes).decode("utf-8"),
        }))

    async def send_function_result(self, call_id: str, result: dict):
        """
        After your LangGraph agent runs a tool, send the result back to OpenAI
        so it can continue generating its response.
        """
        await self._ws.send(json.dumps({
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps(result),
            }
        }))
        # Tell OpenAI to continue speaking with this result
        await self._ws.send(json.dumps({"type": "response.create"}))

    async def cancel_response(self):
        """User interrupted the bot — stop current audio response."""
        await self._ws.send(json.dumps({"type": "response.cancel"}))

    async def receive_events(self):
        """Async generator — yields parsed OpenAI events one by one."""
        async for raw in self._ws:
            yield json.loads(raw)

    async def disconnect(self):
        if self._ws:
            await self._ws.close()
            print(f"[{self.session_id}] Bridge disconnected")
```

### Update voice endpoint in `app/api/v1/websocket.py`

```python
from app.services.realtime_bridge import RealtimeBridge
import base64

SYSTEM_PROMPT = """You are {bot_name}, a friendly customer support agent for {company}.

Personality:
- Warm, helpful, professional
- This is a VOICE conversation — speak naturally, no bullet points
- Keep responses short (2-3 sentences max unless asked for detail)
- Match the customer's language: Hindi, English, or Hinglish

Rules:
- Only answer questions about {company}'s products and services
- If you don't know, say so honestly
- Never guess or make up information
"""


@router.websocket("/ws/voice/{session_id}")
async def voice_bridge(websocket: WebSocket, session_id: str):
    await websocket.accept()

    from app.core.config import get_settings
    s = get_settings()
    prompt = SYSTEM_PROMPT.format(bot_name=s.bot_name, company=s.company_name)

    # Tools will be added in Phase 6 — empty for now
    bridge = RealtimeBridge(session_id=session_id, system_prompt=prompt, tools=[])
    await bridge.connect()

    user_transcript = ""
    bot_transcript = ""

    async def browser_to_openai():
        try:
            while True:
                data = await websocket.receive()

                if "bytes" in data:
                    # Raw PCM16 audio from mic
                    await bridge.send_audio_chunk(data["bytes"])

                elif "text" in data:
                    msg = json.loads(data["text"])
                    if msg.get("type") == "interrupt":
                        await bridge.cancel_response()

        except WebSocketDisconnect:
            print(f"[{session_id}] Browser disconnected")

    async def openai_to_browser():
        nonlocal user_transcript, bot_transcript

        async for event in bridge.receive_events():
            etype = event.get("type", "")

            # Audio response chunk — forward immediately
            if etype == "response.audio.delta":
                await websocket.send_bytes(
                    base64.b64decode(event.get("delta", ""))
                )

            # User transcript
            elif etype == "conversation.item.input_audio_transcription.completed":
                user_transcript = event.get("transcript", "")
                print(f"[{session_id}] 🎤 User: {user_transcript}")
                await websocket.send_text(json.dumps({
                    "type": "user_transcript",
                    "text": user_transcript
                }))

            # Bot text (streaming)
            elif etype == "response.text.delta":
                bot_transcript += event.get("delta", "")

            # Response complete
            elif etype == "response.done":
                print(f"[{session_id}] 🤖 Bot: {bot_transcript[:80]}...")
                await websocket.send_text(json.dumps({"type": "response_done"}))
                user_transcript = ""
                bot_transcript = ""

            # VAD feedback
            elif etype == "input_audio_buffer.speech_started":
                await websocket.send_text(json.dumps({"type": "speech_started"}))

            elif etype == "input_audio_buffer.speech_stopped":
                await websocket.send_text(json.dumps({"type": "speech_stopped"}))

            # Errors
            elif etype == "error":
                err = event.get("error", {}).get("message", "Unknown")
                print(f"[{session_id}] ❌ Error: {err}")
                await websocket.send_text(json.dumps({"type": "error", "message": err}))

    try:
        await asyncio.gather(
            browser_to_openai(),
            openai_to_browser(),
            return_exceptions=True
        )
    finally:
        await bridge.disconnect()
```

### Test audio without frontend

Create `tests/test_audio_bridge.py`:

```python
"""
Simulates the browser sending audio to our server.
Requires: tests/your_recording.wav (24kHz, mono, 16-bit PCM)

To create a test WAV with correct format using ffmpeg:
  ffmpeg -i your_recording.wav -ar 24000 -ac 1 -f s16le tests/your_recording.wav
"""
import asyncio
import json
import wave
import websockets


async def test():
  async with websockets.connect("ws://localhost:8000/ws/voice/audio-test-001") as ws:
    print("Connected to server")

    with wave.open("your_recording.wav", "rb") as wf:
      assert wf.getframerate() == 24000, f"Need 24kHz, got {wf.getframerate()}"
      assert wf.getnchannels() == 1, "Need mono"

      chunk = 4800  # 200ms at 24kHz
      while frames := wf.readframes(chunk):
        await ws.send(frames)  # send as raw bytes
        await asyncio.sleep(0.2)  # simulate real-time

    print("Audio sent, listening for response...")

    for _ in range(60):
      try:
        msg = await asyncio.wait_for(ws.recv(), timeout=2.0)
        if isinstance(msg, bytes):
          print(f"  🔊 Audio chunk received: {len(msg)} bytes")
        else:
          e = json.loads(msg)
          print(f"  📨 Event: {e.get('type')} {e.get('text', '')}")
          if e.get("type") == "response_done":
            print("Done!")
            break
      except asyncio.TimeoutError:
        print("Timeout — no more events")
        break


asyncio.run(test())
```

---

## 9. Phase 6 — LangGraph Agent Layer

**Goal:** Wire LangGraph so it runs when OpenAI fires a function call. You get full control, observability, and tool execution — while OpenAI still handles the voice layer.

### 🤔 Decision Point: Where Exactly Does LangGraph Sit?

```
OpenAI fires: response.function_call_arguments.done
                           ↓
           Our WebSocket handler receives it
                           ↓
           We call: result = await agent.run(func_name, args)
                           ↓
           LangGraph executes the tool graph
                           ↓
           We send result back: bridge.send_function_result(call_id, result)
                           ↓
           OpenAI speaks the result
```

LangGraph runs **synchronously within our async handler** — it's a function call, not a background task. This is fine because tool execution is fast (DB query = <50ms). If a tool is slow (external API), you'd run it in a background task and handle the response asynchronously.

### Why This Beats Hardcoded if/else Tool Routing

Without LangGraph:
```python
if func_name == "get_order":
    result = await get_order(args)
elif func_name == "check_refund":
    result = await check_refund(args)
elif func_name == "escalate":
    result = await escalate(args)
# ... grows forever, no observability, no retry logic
```

With LangGraph:
```python
result = await agent.run(func_name, args, session_id)
# LangGraph handles routing, retries, state, LangSmith tracing
```

### Define the Tool Functions

These are the actual business logic functions. They're plain Python — no LangGraph here yet.

Create `app/services/tools.py`:

```python
"""
Business logic functions that the agent can call.
Each function represents a capability of the customer support bot.
Add new tools here as the business requires.
"""
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.logging import logger


async def get_order_status(order_id: str, db: AsyncSession = None) -> dict:
    """
    Look up an order's status.
    In demo: returns mock data.
    In production: queries your orders DB or ERP system.
    """
    logger.info(f"Tool call: get_order_status({order_id})")

    # DEMO: mock response
    # PRODUCTION: replace with actual DB query
    mock_orders = {
        "ORD001": {"status": "shipped", "eta": "tomorrow", "carrier": "BlueDart"},
        "ORD002": {"status": "processing", "eta": "3 days", "carrier": None},
        "ORD003": {"status": "delivered", "delivered_at": "yesterday"},
    }

    order = mock_orders.get(order_id.upper())
    if not order:
        return {"error": f"Order {order_id} not found"}

    return {"order_id": order_id, **order}


async def get_refund_policy(product_type: str = "general") -> dict:
    """Return the refund policy for a product type."""
    logger.info(f"Tool call: get_refund_policy({product_type})")

    policies = {
        "general": "30-day return policy. Item must be unused and in original packaging.",
        "electronics": "15-day return policy. Must include all accessories and original box.",
        "software": "No refunds on digital products once downloaded.",
    }
    return {"policy": policies.get(product_type, policies["general"])}


async def escalate_to_human(reason: str, session_id: str) -> dict:
    """
    Trigger escalation to a human agent.
    In production: create a ticket, notify a live agent queue, etc.
    """
    logger.info(f"Tool call: escalate_to_human(reason={reason}, session={session_id})")

    # PRODUCTION: integrate with your ticketing system (Zendesk, Freshdesk, etc.)
    ticket_id = f"TKT-{session_id[:8].upper()}"
    return {
        "escalated": True,
        "ticket_id": ticket_id,
        "message": f"I've created ticket {ticket_id}. A human agent will contact you within 2 hours."
    }


async def search_faq(query: str) -> dict:
    """Search the FAQ knowledge base."""
    logger.info(f"Tool call: search_faq({query})")

    # PRODUCTION: use a vector DB (Pinecone, Weaviate) with embeddings
    # DEMO: simple keyword matching
    faqs = [
        {"q": "shipping time", "a": "Standard shipping takes 3-5 business days. Express is 1-2 days."},
        {"q": "payment methods", "a": "We accept all major credit cards, UPI, and net banking."},
        {"q": "warranty", "a": "All products come with a 1-year manufacturer warranty."},
    ]

    query_lower = query.lower()
    for faq in faqs:
        if any(word in query_lower for word in faq["q"].split()):
            return {"answer": faq["a"], "source": "faq"}

    return {"answer": "I don't have specific information about that. Let me escalate to a human agent.", "source": "none"}
```

### Create the LangGraph Agent

Create `app/services/agent.py`:

```python
"""
LangGraph agent for customer support tool execution.

Architecture:
- One StateGraph per "agent run" (not per session)
- Graph nodes = individual tools
- Router node decides which tool to call based on function name
- Each node executes the tool and returns result

Why a graph vs simple if/else:
- Extensible: add nodes without touching routing logic
- Observable: LangSmith shows exactly which nodes ran and why
- Stateful: graph state carries context between nodes if needed
- Retryable: LangGraph supports retry logic per node
"""
import asyncio
from typing import TypedDict, Literal, Any
from langgraph.graph import StateGraph, END
from app.services.tools import (
    get_order_status,
    get_refund_policy,
    escalate_to_human,
    search_faq,
)
from app.core.logging import logger


# ── Agent State ───────────────────────────────────────────────────────────────
class AgentState(TypedDict):
    """
    The state that flows through the graph.
    Each node can read and update this state.
    """
    function_name: str        # which function OpenAI wants to call
    function_args: dict       # arguments from OpenAI
    session_id: str           # for context and logging
    result: dict | None       # the tool's output — returned to OpenAI


# ── Tool Nodes ────────────────────────────────────────────────────────────────
# Each node is an async function that takes state, runs a tool, returns updated state.
# This is the LangGraph pattern: nodes transform state.

async def node_get_order_status(state: AgentState) -> AgentState:
    args = state["function_args"]
    result = await get_order_status(
        order_id=args.get("order_id", ""),
    )
    return {**state, "result": result}


async def node_get_refund_policy(state: AgentState) -> AgentState:
    args = state["function_args"]
    result = await get_refund_policy(
        product_type=args.get("product_type", "general"),
    )
    return {**state, "result": result}


async def node_escalate(state: AgentState) -> AgentState:
    args = state["function_args"]
    result = await escalate_to_human(
        reason=args.get("reason", "Customer requested escalation"),
        session_id=state["session_id"],
    )
    return {**state, "result": result}


async def node_search_faq(state: AgentState) -> AgentState:
    args = state["function_args"]
    result = await search_faq(query=args.get("query", ""))
    return {**state, "result": result}


async def node_unknown_tool(state: AgentState) -> AgentState:
    """Fallback for tools not yet implemented."""
    logger.warning(f"Unknown tool called: {state['function_name']}")
    return {**state, "result": {"error": f"Tool '{state['function_name']}' not implemented"}}


# ── Router ────────────────────────────────────────────────────────────────────
def route_by_function_name(state: AgentState) -> str:
    """
    Conditional edge: looks at function_name and routes to the right node.
    This is the LangGraph way to do branching — a function that returns a node name.
    """
    func = state["function_name"]
    routes = {
        "get_order_status":  "get_order_status",
        "get_refund_policy": "get_refund_policy",
        "escalate_to_human": "escalate",
        "search_faq":        "search_faq",
    }
    destination = routes.get(func, "unknown_tool")
    logger.info(f"Agent routing: {func} → {destination}")
    return destination


# ── Build the Graph ───────────────────────────────────────────────────────────
def build_agent_graph() -> StateGraph:
    """
    Constructs and compiles the LangGraph agent.
    Called once at startup, reused for all sessions.

    Graph structure:
        START → router → [get_order_status | get_refund_policy | escalate | search_faq | unknown_tool] → END
    """
    graph = StateGraph(AgentState)

    # Add nodes
    graph.add_node("get_order_status",  node_get_order_status)
    graph.add_node("get_refund_policy", node_get_refund_policy)
    graph.add_node("escalate",          node_escalate)
    graph.add_node("search_faq",        node_search_faq)
    graph.add_node("unknown_tool",      node_unknown_tool)

    # Entry point: conditional routing based on function name
    graph.set_conditional_entry_point(
        route_by_function_name,
        {
            "get_order_status":  "get_order_status",
            "get_refund_policy": "get_refund_policy",
            "escalate":          "escalate",
            "search_faq":        "search_faq",
            "unknown_tool":      "unknown_tool",
        }
    )

    # All nodes go to END after executing
    for node in ["get_order_status", "get_refund_policy", "escalate", "search_faq", "unknown_tool"]:
        graph.add_edge(node, END)

    return graph.compile()


# Singleton — compile once, reuse
_agent_graph = None

def get_agent():
    global _agent_graph
    if _agent_graph is None:
        _agent_graph = build_agent_graph()
        logger.info("LangGraph agent compiled")
    return _agent_graph


# ── Public Interface ──────────────────────────────────────────────────────────
async def run_agent(function_name: str, function_args: dict, session_id: str) -> dict:
    """
    Called by the WebSocket bridge when OpenAI fires a function_call event.

    Returns: dict to send back to OpenAI as function_call_output.
    """
    agent = get_agent()
    initial_state: AgentState = {
        "function_name": function_name,
        "function_args": function_args,
        "session_id": session_id,
        "result": None,
    }

    logger.info(f"[{session_id}] Agent running: {function_name}({function_args})")

    # LangGraph's ainvoke runs the graph asynchronously
    final_state = await agent.ainvoke(initial_state)

    result = final_state.get("result") or {"error": "No result returned"}
    logger.info(f"[{session_id}] Agent result: {result}")
    return result
```

### Define Tool Schemas for OpenAI

Create `app/schemas/tools.py`:

```python
"""
OpenAI function/tool definitions.
These tell OpenAI WHAT tools exist and WHEN to call them.
The actual implementation is in app/services/tools.py.

Keep descriptions clear and specific — OpenAI uses them to decide whether to call the tool.
Vague descriptions = wrong tool called = bad bot experience.
"""

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "name": "get_order_status",
        "description": "Look up the current status, shipping info, and ETA of a customer's order. Call this when the customer asks about their order, delivery, or shipment.",
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": {
                    "type": "string",
                    "description": "The order ID, usually starts with ORD. Ask the customer if they haven't provided it."
                }
            },
            "required": ["order_id"]
        }
    },
    {
        "type": "function",
        "name": "get_refund_policy",
        "description": "Retrieve the return and refund policy. Call this when the customer asks about returns, refunds, or exchanges.",
        "parameters": {
            "type": "object",
            "properties": {
                "product_type": {
                    "type": "string",
                    "enum": ["general", "electronics", "software"],
                    "description": "The type of product. Use 'general' if unsure."
                }
            },
            "required": []
        }
    },
    {
        "type": "function",
        "name": "search_faq",
        "description": "Search the FAQ knowledge base for answers to common questions. Call this before saying you don't know something.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "The customer's question in their own words"
                }
            },
            "required": ["query"]
        }
    },
    {
        "type": "function",
        "name": "escalate_to_human",
        "description": "Escalate the conversation to a human agent. Call this when: the customer is very frustrated, the issue is complex, the customer explicitly asks for a human, or you cannot resolve the issue.",
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {
                    "type": "string",
                    "description": "Brief reason for escalation"
                }
            },
            "required": ["reason"]
        }
    },
]
```

### Wire LangGraph into the WebSocket Handler

Update `app/api/v1/websocket.py` — add function call handling:

```python
import json
import asyncio
import base64
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from app.services.realtime_bridge import RealtimeBridge
from app.services.agent import run_agent
from app.schemas.tools import TOOL_DEFINITIONS
from app.core.config import get_settings
from app.core.logging import logger

router = APIRouter()
settings = get_settings()

SYSTEM_PROMPT = """You are {bot_name}, a friendly customer support agent for {company}.

Personality:
- Warm, helpful, professional
- Voice conversation — speak naturally, no bullet points or lists
- Keep responses to 2-3 sentences unless more detail is needed
- Match the customer's language: Hindi, English, or Hinglish naturally

Rules:
- Use tools proactively — check order status, search FAQ before saying you don't know
- Escalate to human when the customer is frustrated or the issue is unresolvable
- Never make up information

{history}
"""


@router.websocket("/ws/voice/{session_id}")
async def voice_bridge(
    websocket: WebSocket,
    session_id: str,
):
    await websocket.accept()
    logger.info(f"[{session_id}] Session started")

    s = get_settings()
    prompt = SYSTEM_PROMPT.format(
        bot_name=s.bot_name,
        company=s.company_name,
        history="This is the start of the conversation."  # will be replaced in Phase 8
    )

    bridge = RealtimeBridge(
        session_id=session_id,
        system_prompt=prompt,
        tools=TOOL_DEFINITIONS,    # pass tools to OpenAI session config
    )
    await bridge.connect()

    user_transcript = ""
    bot_transcript = ""

    async def browser_to_openai():
        try:
            while True:
                data = await websocket.receive()
                if "bytes" in data:
                    await bridge.send_audio_chunk(data["bytes"])
                elif "text" in data:
                    msg = json.loads(data["text"])
                    if msg.get("type") == "interrupt":
                        await bridge.cancel_response()
        except WebSocketDisconnect:
            logger.info(f"[{session_id}] Browser disconnected")

    async def openai_to_browser():
        nonlocal user_transcript, bot_transcript

        async for event in bridge.receive_events():
            etype = event.get("type", "")

            # ── Audio response ──────────────────────────────────────────
            if etype == "response.audio.delta":
                await websocket.send_bytes(
                    base64.b64decode(event.get("delta", ""))
                )

            # ── User transcript ─────────────────────────────────────────
            elif etype == "conversation.item.input_audio_transcription.completed":
                user_transcript = event.get("transcript", "")
                logger.info(f"[{session_id}] 🎤 {user_transcript}")
                await websocket.send_text(json.dumps({
                    "type": "user_transcript",
                    "text": user_transcript
                }))

            # ── Bot text ────────────────────────────────────────────────
            elif etype == "response.text.delta":
                bot_transcript += event.get("delta", "")

            # ── 🔑 FUNCTION CALL — invoke LangGraph agent ───────────────
            elif etype == "response.function_call_arguments.done":
                func_name = event.get("name", "")
                call_id = event.get("call_id", "")

                try:
                    func_args = json.loads(event.get("arguments", "{}"))
                except json.JSONDecodeError:
                    func_args = {}

                logger.info(f"[{session_id}] 🛠️  Function call: {func_name}({func_args})")

                # Notify browser (optional — good for demo UI)
                await websocket.send_text(json.dumps({
                    "type": "tool_call",
                    "tool": func_name,
                    "args": func_args,
                }))

                # Run LangGraph agent — THIS is where your business logic executes
                result = await run_agent(func_name, func_args, session_id)

                logger.info(f"[{session_id}] 🛠️  Result: {result}")

                # Send result back to OpenAI → it speaks the answer
                await bridge.send_function_result(call_id, result)

                # Notify browser with result
                await websocket.send_text(json.dumps({
                    "type": "tool_result",
                    "tool": func_name,
                    "result": result,
                }))

            # ── Response complete ───────────────────────────────────────
            elif etype == "response.done":
                logger.info(f"[{session_id}] ✅ Response done")
                await websocket.send_text(json.dumps({"type": "response_done"}))
                user_transcript = ""
                bot_transcript = ""

            # ── VAD ─────────────────────────────────────────────────────
            elif etype == "input_audio_buffer.speech_started":
                await websocket.send_text(json.dumps({"type": "speech_started"}))

            elif etype == "input_audio_buffer.speech_stopped":
                await websocket.send_text(json.dumps({"type": "speech_stopped"}))

            # ── Errors ──────────────────────────────────────────────────
            elif etype == "error":
                err = event.get("error", {}).get("message", "Unknown")
                logger.error(f"[{session_id}] ❌ {err}")
                await websocket.send_text(json.dumps({
                    "type": "error", "message": err
                }))

    try:
        await asyncio.gather(
            browser_to_openai(),
            openai_to_browser(),
            return_exceptions=True
        )
    finally:
        await bridge.disconnect()
```

### Test the Agent in Isolation

Create `tests/test_agent.py`:

```python
"""
Test LangGraph agent WITHOUT the voice layer.
Run: python tests/test_agent.py
"""
import asyncio
from app.services.agent import run_agent


async def test():
    print("=== Testing LangGraph Agent ===\n")

    # Test 1: Order status
    result = await run_agent(
        function_name="get_order_status",
        function_args={"order_id": "ORD001"},
        session_id="test-session"
    )
    print(f"get_order_status: {result}")
    assert result.get("status") == "shipped"

    # Test 2: Refund policy
    result = await run_agent(
        function_name="get_refund_policy",
        function_args={"product_type": "electronics"},
        session_id="test-session"
    )
    print(f"get_refund_policy: {result}")
    assert "15-day" in result.get("policy", "")

    # Test 3: Unknown order
    result = await run_agent(
        function_name="get_order_status",
        function_args={"order_id": "ORD999"},
        session_id="test-session"
    )
    print(f"unknown order: {result}")
    assert "error" in result

    # Test 4: Unknown function (should not crash)
    result = await run_agent(
        function_name="nonexistent_tool",
        function_args={},
        session_id="test-session"
    )
    print(f"unknown function: {result}")
    assert "error" in result

    print("\n✅ All agent tests passed")


asyncio.run(test())
```

Run: `python tests/test_agent.py`

✅ See `All agent tests passed` → LangGraph agent works.

> **💡 Enable LangSmith Tracing:**  
> Add to `.env`:
> ```
> LANGCHAIN_TRACING_V2=true
> LANGCHAIN_API_KEY=ls-your-key
> LANGCHAIN_PROJECT=voicebot-demo
> ```
> Now every agent run appears in LangSmith with full trace — which node ran, inputs, outputs, timing. Invaluable for debugging tool call issues.

---

## 10. Phase 7 — Database: SQLite vs PostgreSQL

### 🤔 Decision Point: SQLite vs PostgreSQL

**What we chose:** SQLite for demo, PostgreSQL path built in from day one.

| | SQLite | PostgreSQL |
|---|---|---|
| Setup | Zero — single file | Needs server running |
| For demo | ✅ Perfect | Overkill |
| Concurrent writes | ❌ One writer at a time | ✅ Full concurrency |
| Production ready | ❌ | ✅ |
| Switching cost | Change one env var | Change one env var |

**The key insight:** We use SQLAlchemy as an abstraction layer. The entire codebase is identical for both databases. The only difference is:
```
# SQLite:
DATABASE_URL=sqlite+aiosqlite:///./voicebot.db

# PostgreSQL:
DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/voicebot
```

**When to switch to PostgreSQL:**
- More than one concurrent user
- Deploying to a server
- You need full-text search on conversation history
- You need multiple services reading the same DB

**How to run PostgreSQL locally for development:**
```bash
# Using Docker (easiest):
docker run -d \
  --name voicebot-pg \
  -e POSTGRES_USER=voicebot \
  -e POSTGRES_PASSWORD=password \
  -e POSTGRES_DB=voicebot \
  -p 5432:5432 \
  postgres:16
```

### `app/db/models.py`

```python
from sqlalchemy import Column, String, Text, DateTime, Integer, Boolean, ForeignKey, Index
from sqlalchemy.orm import declarative_base, relationship
from sqlalchemy.sql import func
import uuid

Base = declarative_base()


def gen_uuid():
    return str(uuid.uuid4())


class Session(Base):
    """
    One session = one phone call / one chat window lifetime.
    The session_id in our WebSocket URL maps to this.
    """
    __tablename__ = "sessions"

    id             = Column(String(36), primary_key=True, default=gen_uuid)
    user_identifier = Column(String(255), nullable=True)   # phone/email (for production)
    created_at     = Column(DateTime(timezone=True), server_default=func.now())
    last_active    = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    is_active      = Column(Boolean, default=True)

    # Relationship — SQLAlchemy handles the join for you
    turns = relationship("ConversationTurn", back_populates="session", lazy="dynamic")


class ConversationTurn(Base):
    """
    One user message or one bot response = one turn.
    Stored as text (from Realtime API transcripts).
    """
    __tablename__ = "conversation_turns"

    id         = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(36), ForeignKey("sessions.id"), nullable=False)
    role       = Column(String(20), nullable=False)   # "user" or "assistant"
    content    = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    session = relationship("Session", back_populates="turns")

    # Index for fast history queries — critical for production
    __table_args__ = (
        Index("ix_turns_session_created", "session_id", "created_at"),
    )
```

> **💡 Production thinking — why the index?**  
> Every time a user calls back, you run: `SELECT * FROM conversation_turns WHERE session_id = ? ORDER BY created_at DESC LIMIT 8`.  
> Without an index, PostgreSQL scans every row. With the index, it's an instant lookup. For thousands of sessions with thousands of turns each, this matters.

### `app/db/database.py`

```python
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.pool import NullPool
from app.core.config import get_settings
from app.db.models import Base

settings = get_settings()


def create_engine():
    """
    Creates the right engine based on DATABASE_URL.
    SQLite and PostgreSQL have different optimal settings.
    """
    url = settings.database_url

    if url.startswith("sqlite"):
        # SQLite: NullPool is better for async SQLite
        return create_async_engine(
            url,
            echo=settings.debug,
            connect_args={"check_same_thread": False},
        )
    else:
        # PostgreSQL: use connection pooling
        return create_async_engine(
            url,
            echo=settings.debug,
            pool_size=10,          # max 10 persistent connections
            max_overflow=20,       # up to 20 extra connections on spike
            pool_pre_ping=True,    # test connection before using (handles DB restarts)
        )


engine = create_engine()

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,    # objects remain usable after commit
)


async def init_db():
    """
    Create all tables on startup.
    DEMO only — in production use Alembic migrations.
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db():
    """FastAPI dependency — provides a DB session per request."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
```

> **💡 Production thinking — Alembic migrations:**  
> `create_all()` creates tables but can't modify existing ones. When you add a column in production, you need Alembic:
> ```bash
> alembic init alembic
> alembic revision --autogenerate -m "add user_identifier to sessions"
> alembic upgrade head
> ```
> Set this up before going to production — retrofitting migrations later is painful.

---

## 11. Phase 8 — Persistent Memory with LangChain

**Goal:** Bot remembers previous conversations. User calls back → bot knows them.

### 🤔 Decision Point: LangChain Memory vs Custom SQL Query

**Options:**
- **LangChain `ConversationBufferWindowMemory`** — built-in, stores last N messages, easy to use. But not persistent across processes by default.
- **LangChain + SQLite/PostgreSQL message store** — persistent, uses LangChain's `SQLChatMessageHistory`
- **Custom SQL query** — full control, simpler, no extra dependency

**What we chose:** Custom SQL query for persistence, but formatted in LangChain's message style so it's compatible if you later use LangChain chains.

**Why not LangChain `SQLChatMessageHistory` directly?**
- It creates its own table schema — conflicts with our existing `conversation_turns` table
- We want to use our own DB session (from FastAPI's dependency injection), not LangChain managing its own connection
- More control over what history gets injected and how

**When would you use `SQLChatMessageHistory`?**
- If you're building a full LangChain chain (not Realtime API)
- If you don't have an existing DB schema
- If you want plug-and-play with LangChain memory modules

### `app/services/memory.py`

```python
"""
Conversation memory service.

Responsibilities:
- Save user and bot turns to DB after each exchange
- Load conversation history for a session
- Format history into the system prompt

Why inject history into the system prompt instead of the conversation?
- OpenAI Realtime sessions don't support injecting past conversation items
- The system prompt is the only place to give the model "memory" of past sessions
- We inject the last N turns as a text block — simple and effective
"""
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc
from app.db.models import Session, ConversationTurn
from app.core.logging import logger
import uuid


async def get_or_create_session(db: AsyncSession, session_id: str | None = None) -> Session:
    """
    If session_id exists in DB → resume it (persistent memory).
    Otherwise → create new session.

    This is how persistent memory works: same session_id = same history.
    The browser should store the session_id (localStorage or cookie) and
    reuse it on reconnect.
    """
    if session_id:
        result = await db.execute(
            select(Session).where(Session.id == session_id)
        )
        session = result.scalar_one_or_none()
        if session:
            logger.info(f"Resumed session: {session_id}")
            return session

    # New session
    session = Session(id=session_id or str(uuid.uuid4()))
    db.add(session)
    await db.commit()
    await db.refresh(session)
    logger.info(f"New session: {session.id}")
    return session


async def save_turn(db: AsyncSession, session_id: str, role: str, content: str):
    """Save one turn (user or assistant) to DB."""
    if not content.strip():
        return   # don't save empty transcripts

    turn = ConversationTurn(session_id=session_id, role=role, content=content)
    db.add(turn)
    await db.commit()
    logger.debug(f"Saved [{role}] turn for {session_id}")


async def build_history_context(db: AsyncSession, session_id: str, limit: int = 10) -> str:
    """
    Load the last `limit` turns and format them as a text block
    to inject into the system prompt.

    Why limit=10?
    - More context = better memory BUT higher token cost
    - For a customer support call, last 10 turns (~5 exchanges) is usually enough
    - If sessions are long, implement summarization (see Production Tips below)
    """
    result = await db.execute(
        select(ConversationTurn)
        .where(ConversationTurn.session_id == session_id)
        .order_by(desc(ConversationTurn.created_at))
        .limit(limit)
    )
    turns = list(reversed(result.scalars().all()))

    if not turns:
        return "This is the start of this conversation. No prior history."

    lines = ["=== Previous Conversation History ==="]
    for turn in turns:
        prefix = "Customer" if turn.role == "user" else "Agent (you)"
        lines.append(f"{prefix}: {turn.content}")
    lines.append("=== End of History ===")
    lines.append("Continue the conversation naturally based on this history.")

    return "\n".join(lines)


# ── Production Tip: Memory Compression ────────────────────────────────────────
# When history gets long (20+ turns), inject a summary instead of raw turns.
# Uncomment and use this once your sessions get long:
#
# async def summarize_history(turns: list[ConversationTurn]) -> str:
#     """Use GPT-4o-mini to compress long history into a brief summary."""
#     from openai import AsyncOpenAI
#     client = AsyncOpenAI()
#     
#     history_text = "\n".join([
#         f"{'Customer' if t.role == 'user' else 'Agent'}: {t.content}"
#         for t in turns
#     ])
#     
#     response = await client.chat.completions.create(
#         model="gpt-4o-mini",
#         messages=[{
#             "role": "user",
#             "content": f"Summarize this customer support conversation in 3 sentences, "
#                        f"focusing on the customer's issues and what was resolved:\n\n{history_text}"
#         }],
#         max_tokens=150
#     )
#     return f"Previous conversation summary: {response.choices[0].message.content}"
```

### Update Voice Endpoint with Memory

Update `app/api/v1/websocket.py`:

```python
from app.db.database import get_db
from app.services.memory import get_or_create_session, save_turn, build_history_context


@router.websocket("/ws/voice/{session_id}")
async def voice_bridge(
    websocket: WebSocket,
    session_id: str,
    db: AsyncSession = Depends(get_db),   # inject DB session
):
    await websocket.accept()

    # ── Load memory ──────────────────────────────────────────────────────
    db_session = await get_or_create_session(db, session_id)
    history = await build_history_context(db, db_session.id)

    s = get_settings()
    prompt = SYSTEM_PROMPT.format(
        bot_name=s.bot_name,
        company=s.company_name,
        history=history,         # inject history into system prompt
    )

    bridge = RealtimeBridge(
        session_id=db_session.id,
        system_prompt=prompt,
        tools=TOOL_DEFINITIONS,
    )
    await bridge.connect()

    user_transcript = ""
    bot_transcript = ""

    async def browser_to_openai():
        # ... same as before ...

    async def openai_to_browser():
        nonlocal user_transcript, bot_transcript
        async for event in bridge.receive_events():
            etype = event.get("type", "")

            # ... audio, speech events same as before ...

            elif etype == "response.done":
                # Save this exchange to DB for future sessions
                if user_transcript:
                    await save_turn(db, db_session.id, "user", user_transcript)
                if bot_transcript:
                    await save_turn(db, db_session.id, "assistant", bot_transcript)

                await websocket.send_text(json.dumps({"type": "response_done"}))
                user_transcript = ""
                bot_transcript = ""

            # ... function calls, errors same as before ...
```

---

## 12. Wiring Everything Together — Final `main.py`

```python
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import os

from app.core.config import get_settings
from app.core.logging import setup_logging, logger
from app.db.database import init_db
from app.api.v1.websocket import router as ws_router
from app.services.agent import get_agent  # pre-compile LangGraph on startup

settings = get_settings()
setup_logging(debug=settings.debug)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown logic."""
    logger.info("Starting Voicebot server...")

    # Initialize DB (create tables if not exist)
    await init_db()
    logger.info(f"Database ready: {settings.database_url.split('///')[0]}")

    # Pre-compile LangGraph agent (avoids cold start on first request)
    get_agent()
    logger.info("LangGraph agent compiled")

    yield  # server is running

    logger.info("Shutting down...")


app = FastAPI(
    title="S2S Voicebot",
    description="Customer Support Voice Agent — OpenAI Realtime + LangGraph",
    version="1.0.0",
    lifespan=lifespan,
)

# CORS — needed so browser HTML files can connect to our WS server
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],        # tighten to specific domain in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# API routes
app.include_router(ws_router)

# Serve frontend static files (when built)
if os.path.exists("frontend"):
    app.mount("/", StaticFiles(directory="frontend", html=True), name="static")


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "model": settings.openai_realtime_model,
        "db": "sqlite" if "sqlite" in settings.database_url else "postgresql",
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=settings.app_port,
        reload=settings.debug,
    )
```

### `app/core/logging.py`

```python
import logging
import sys


def setup_logging(debug: bool = False):
    level = logging.DEBUG if debug else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)


logger = logging.getLogger("voicebot")
```

---

## 13. Debugging Cheatsheet

### WebSocket won't connect (browser side)
- Server running? → `http://localhost:8000/health`
- URL is `ws://` not `http://`? (common mistake)
- Missing `await websocket.accept()`? Connection hangs silently.
- CORS blocking? Add CORSMiddleware in main.py

### OpenAI connection fails
- API key correct? Check platform.openai.com → Usage
- Realtime API access enabled? Not all accounts have it by default
- Using `wss://` not `ws://` for OpenAI
- `OpenAI-Beta: realtime=v1` header present?

### Bot never responds to audio
- Add this to `openai_to_browser()` to see ALL events:
  ```python
  async for event in bridge.receive_events():
      print(f"EVENT: {event.get('type')}")  # log everything first
  ```
- Getting `speech_started`? If no → audio format wrong (PCM16, 24kHz, mono)
- Getting `speech_stopped`? If no → silence detection not triggering (adjust threshold)
- Getting `response.audio.delta`? If no → check session config (modalities includes "audio"?)

### LangGraph agent not called
- Getting `response.function_call_arguments.done` event? Log it.
- If no → tools not in session config? Check `bridge.tools` is non-empty
- If yes → check your `run_agent` function is being awaited correctly

### Memory not working
- Same `session_id` being used? Check browser is reusing it
- Turns actually saved? Check DB: `sqlite3 voicebot.db "SELECT * FROM conversation_turns LIMIT 5;"`
- History injected into prompt? Log `prompt` before passing to RealtimeBridge

### `asyncio.gather` one task dying silently
```python
results = await asyncio.gather(task_a(), task_b(), return_exceptions=True)
for r in results:
    if isinstance(r, Exception):
        logger.error(f"Task failed: {r}", exc_info=r)
```

### PostgreSQL connection refused
- Is the DB running? `docker ps` or check your postgres service
- DATABASE_URL correct? `postgresql+asyncpg://user:password@localhost:5432/dbname`
- `asyncpg` installed? `uv add asyncpg`

---

## 14. Build Order Summary

Follow this order. Each phase is testable before moving on. **Never debug two new things at once.**

```
Phase 1 — Setup
  ✓ Folder structure created
  ✓ Dependencies installed
  ✓ config.py reads .env
  ✓ uvicorn main:app → /health returns ok

Phase 2 — WebSocket Basics
  ✓ Echo WebSocket endpoint
  ✓ test.html connects and echoes
  LEARNED: accept(), receive_text(), send_text(), WebSocketDisconnect

Phase 3 — OpenAI Realtime (isolated)
  ✓ tests/test_openai_connection.py runs
  ✓ Text response received
  LEARNED: session lifecycle, event loop, session.update, response.create

Phase 4 — Double Bridge (text)
  ✓ /ws/chat/{id} endpoint
  ✓ Browser types → streaming text response
  LEARNED: asyncio.gather, proxy pattern, return_exceptions

Phase 5 — Audio
  ✓ RealtimeBridge class
  ✓ /ws/voice/{id} endpoint
  ✓ tests/test_audio_bridge.py sends WAV, receives audio bytes
  LEARNED: PCM16 format, send_audio_chunk, VAD events

Phase 6 — LangGraph Agent
  ✓ tools.py (business logic functions)
  ✓ agent.py (StateGraph with nodes + router)
  ✓ tests/test_agent.py all pass
  ✓ Function call events handled in voice bridge
  LEARNED: StateGraph, conditional routing, ainvoke

Phase 7 — Database
  ✓ db/models.py (Session + ConversationTurn)
  ✓ db/database.py (SQLite working, PostgreSQL path ready)
  ✓ Tables created on startup

Phase 8 — Memory
  ✓ memory.py (save_turn, build_history_context)
  ✓ Voice endpoint loads history → injects into prompt
  ✓ Turns saved after response.done
  ✓ Call back with same session_id → bot remembers

Phase 9 — Frontend (AI-generated)
  ⬜ Generate frontend/index.html with AI
  ⬜ Connect to ws://localhost:8000/ws/voice/{session_id}
  ⬜ Implement PCM16 audio capture and playback
  ⬜ Show transcripts, VAD indicator, tool call display

Production Upgrades (later)
  ⬜ Swap SQLite → PostgreSQL (change one env var)
  ⬜ Alembic migrations
  ⬜ LangSmith tracing enabled
  ⬜ Auth on WebSocket endpoint
  ⬜ Deploy to Railway / VPS
```

---

## Decision Log — Quick Reference

| Decision | What We Chose | Why | Alternative & When |
|---|---|---|---|
| Transport | WebSocket | Bidirectional streaming, always-open | REST if batch/async; SSE if server→client only |
| Concurrency | asyncio.gather | I/O bound, FastAPI native | threading if CPU-bound work needed |
| Realtime model | gpt-4o-mini-realtime | Cost ($0.06/min audio in) vs quality | gpt-4o-realtime if quality critical |
| VAD | server_vad | Zero config, handles it for us | disabled (manual) for noisy environments |
| Agent framework | LangGraph | You know it, extensible, LangSmith tracing | Native function calling if simpler logic only |
| Agent placement | Function call layer only | OpenAI owns STT/LLM/TTS | Whole pipeline if switching away from Realtime API |
| DB for demo | SQLite | Zero setup, single file | PostgreSQL immediately if multi-user |
| DB for production | PostgreSQL | Concurrent writes, full features | SQLite never in production |
| Memory strategy | History in system prompt | Only option with Realtime API | LangChain ConversationBufferMemory for text pipelines |
| Architecture | Monolith | Shared WS state, simpler | Microservices if 1000+ concurrent sessions |

---

*Learning Guide v2.0 | OpenAI Realtime + FastAPI + LangGraph + SQLite/PostgreSQL*  
*Build slow. Understand everything. Then go fast.*