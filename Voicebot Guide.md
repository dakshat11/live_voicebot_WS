# 🎙️ S2S Voicebot — End-to-End Developer Guide
> **Stack:** OpenAI Realtime API · FastAPI · WebSockets · SQLite · Python  
> **Use case:** Customer Support Agent (Hinglish)  
> **Target:** Single-user localhost demo, production-thinking baked in

---

## Table of Contents

1. [Mental Model — How to Think About This Project](#1-mental-model)
2. [Architecture Overview](#2-architecture-overview)
3. [Project Structure](#3-project-structure)
4. [Environment & Dependencies](#4-environment--dependencies)
5. [Core Config Layer](#5-core-config-layer)
6. [Database Layer — Persistent Memory](#6-database-layer--persistent-memory)
7. [Session Manager](#7-session-manager)
8. [OpenAI Realtime API — Deep Dive](#8-openai-realtime-api--deep-dive)
9. [WebSocket Bridge — The Heart of the App](#9-websocket-bridge--the-heart-of-the-app)
10. [System Prompt — Customer Support Persona](#10-system-prompt--customer-support-persona)
11. [API Routes](#11-api-routes)
12. [main.py — Wiring Everything Together](#12-mainpy--wiring-everything-together)
13. [Build Order — What to Code First](#13-build-order--what-to-code-first)
14. [Testing Without a Frontend](#14-testing-without-a-frontend)
15. [Common Problems & How to Think Through Them](#15-common-problems--how-to-think-through-them)
16. [Production Upgrade Path (Tips)](#16-production-upgrade-path-tips)

---

## 1. Mental Model

Before writing a single line of code, internalize this thinking pattern. Every senior developer runs through this loop mentally:

### The Three Questions for Every Layer

```
1. What does this layer RECEIVE?
2. What does this layer DO?
3. What does this layer SEND?
```

Applied to our voicebot:

| Layer | Receives | Does | Sends |
|---|---|---|---|
| Frontend (later) | User microphone | Encodes to PCM16 audio | Audio chunks over WebSocket |
| Our FastAPI WS | Audio bytes from browser | Bridges to OpenAI Realtime | Events back to browser |
| OpenAI Realtime | Audio + session config | STT + LLM + TTS in one | Audio response + transcript |
| Session Manager | session_id | Loads/saves conversation history | Context to inject into session |
| DB Layer | SQL queries | Persists conversations | Stored rows |

### The Latency Mindset

> "Every millisecond you add is a millisecond the user feels the bot is dumb."

- OpenAI Realtime API already handles STT+LLM+TTS internally — don't fight it
- Your job as the backend is to be a **thin, fast bridge** — not a heavy processor
- Avoid any synchronous blocking calls in the WebSocket handler
- Think in **streams** not **requests** — audio comes in chunks, responses go out in chunks

### The Reliability Mindset (even for demo)

- WebSocket connections **will** drop — always handle disconnect gracefully
- OpenAI API **will** timeout occasionally — always have error event handling
- Audio **will** have silence/noise — trust OpenAI's built-in VAD (Voice Activity Detection)

---

## 2. Architecture Overview

```
┌─────────────────────────────────────────────────────────────┐
│                        BROWSER                               │
│   Microphone → MediaRecorder → WebSocket Client             │
│   WebSocket Client → AudioContext → Speaker                 │
└───────────────────────┬─────────────────────────────────────┘
                        │  ws://localhost:8000/ws/voice/{session_id}
                        │  (raw PCM16 audio chunks + JSON events)
┌───────────────────────▼─────────────────────────────────────┐
│                     FASTAPI BACKEND                          │
│                                                              │
│  ┌─────────────────────────────────────────────────────┐    │
│  │              WebSocket Bridge Handler                │    │
│  │  - Accepts browser WS connection                    │    │
│  │  - Opens second WS to OpenAI Realtime API           │    │
│  │  - Forwards audio: Browser → OpenAI                 │    │
│  │  - Forwards audio: OpenAI → Browser                 │    │
│  │  - Listens for events (transcript, errors, done)    │    │
│  └──────────────┬──────────────────────────────────────┘    │
│                 │                                            │
│  ┌──────────────▼──────────────────────────────────────┐    │
│  │              Session Manager                         │    │
│  │  - Load conversation history from DB                │    │
│  │  - Build context string for system prompt           │    │
│  │  - Save new turns after each exchange               │    │
│  └──────────────┬──────────────────────────────────────┘    │
│                 │                                            │
│  ┌──────────────▼──────────────────────────────────────┐    │
│  │              SQLite Database                         │    │
│  │  - sessions table                                   │    │
│  │  - conversation_turns table                         │    │
│  └─────────────────────────────────────────────────────┘    │
└───────────────────────┬─────────────────────────────────────┘
                        │  wss://api.openai.com/v1/realtime
                        │  (WebSocket, audio + JSON events)
┌───────────────────────▼─────────────────────────────────────┐
│                  OPENAI REALTIME API                         │
│   - Built-in VAD (detects when user stops speaking)         │
│   - STT (Whisper-level transcription)                       │
│   - GPT-4o Realtime model                                   │
│   - TTS (responds in audio directly)                        │
└─────────────────────────────────────────────────────────────┘
```

### Key Insight — The "Double WebSocket" Pattern

Your FastAPI server is NOT a passive server here. It **actively maintains two WebSocket connections simultaneously**:
1. **Inbound WS** — from the browser to your server
2. **Outbound WS** — from your server to OpenAI Realtime API

Your server's job is to **proxy** audio and events between them, while injecting your business logic (session context, logging, error handling) in between.

---

## 3. Project Structure

```
Live_Voice_chat/
├── app/
│   ├── api/
│   │   └── v1/
│   │       ├── __init__.py
│   │       ├── websocket.py        ← WS endpoint + bridge logic
│   │       └── sessions.py         ← REST: list/delete sessions
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py               ← Settings via pydantic-settings
│   │   └── logging.py              ← Structured logging setup
│   ├── db/                         ← NEW: add this folder
│   │   ├── __init__.py
│   │   ├── database.py             ← SQLite connection + init
│   │   └── models.py               ← Table definitions (SQLAlchemy)
│   ├── services/
│   │   ├── __init__.py
│   │   ├── session_manager.py      ← Load/save conversation history
│   │   └── realtime_bridge.py      ← OpenAI Realtime WS client logic
│   ├── schemas/
│   │   ├── __init__.py
│   │   └── events.py               ← Pydantic models for WS events
│   └── __init__.py
├── frontend/                       ← Will be built with AI later
│   ├── index.html
│   ├── app.js
│   └── style.css
├── tests/
│   ├── test_session_manager.py
│   └── test_bridge.py
├── main.py
├── .env
├── .env.example
├── pyproject.toml
└── README.md
```

---

## 4. Environment & Dependencies

### `.env` file

```env
# OpenAI
OPENAI_API_KEY=sk-...
OPENAI_REALTIME_MODEL=gpt-4o-realtime-preview-2024-12-17

# App
APP_HOST=0.0.0.0
APP_PORT=8000
DEBUG=true

# Database
DATABASE_URL=sqlite:///./voicebot.db

# Voice settings
VOICE=alloy
# Options: alloy, echo, fable, onyx, nova, shimmer
# For Indian accent feel: nova or shimmer work well

# System prompt config
BOT_NAME=Priya
COMPANY_NAME=DemoTech
```

### `pyproject.toml` dependencies to add

```toml
[project]
dependencies = [
    "fastapi>=0.115.0",
    "uvicorn[standard]>=0.30.0",
    "websockets>=13.0",
    "openai>=1.50.0",           # has Realtime API support
    "sqlalchemy>=2.0.0",
    "aiosqlite>=0.20.0",        # async SQLite driver
    "pydantic-settings>=2.0.0",
    "python-dotenv>=1.0.0",
    "httpx>=0.27.0",            # for async HTTP if needed
]
```

Install with:
```bash
uv add fastapi uvicorn[standard] websockets openai sqlalchemy aiosqlite pydantic-settings python-dotenv httpx
```

> **💡 Production Thinking:** In production you'd swap SQLite for PostgreSQL and `aiosqlite` for `asyncpg`. The SQLAlchemy abstraction means you only change the `DATABASE_URL` env var and the async driver — nothing else.

---

## 5. Core Config Layer

### `app/core/config.py`

```python
from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache


class Settings(BaseSettings):
    # OpenAI
    openai_api_key: str
    openai_realtime_model: str = "gpt-4o-realtime-preview-2024-12-17"

    # App
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    debug: bool = False

    # Database
    database_url: str = "sqlite+aiosqlite:///./voicebot.db"

    # Voice
    voice: str = "alloy"

    # Bot persona
    bot_name: str = "Priya"
    company_name: str = "DemoTech"

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False)


@lru_cache()
def get_settings() -> Settings:
    return Settings()
```

> **💡 Why `lru_cache`?** Settings are read from `.env` once and cached. In production, this matters — you don't want to re-read the filesystem on every request. The cache is also easy to clear in tests.

### `app/core/logging.py`

```python
import logging
import sys


def setup_logging(debug: bool = False):
    level = logging.DEBUG if debug else logging.INFO
    
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    
    # Silence noisy libraries
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger("voicebot")
```

---

## 6. Database Layer — Persistent Memory

### Why SQLite for demo?

SQLite is a single file, zero-config, perfectly fine for one user. When you go to production, swap to PostgreSQL — SQLAlchemy handles the rest.

### `app/db/models.py`

```python
from sqlalchemy import Column, String, Text, DateTime, Integer, ForeignKey
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.sql import func
import uuid

Base = declarative_base()


def generate_uuid():
    return str(uuid.uuid4())


class Session(Base):
    """
    Represents one conversation session.
    A session = one phone call / one chat window lifetime.
    """
    __tablename__ = "sessions"

    id = Column(String, primary_key=True, default=generate_uuid)
    user_identifier = Column(String, nullable=True)   # phone number, email, etc.
    created_at = Column(DateTime, server_default=func.now())
    last_active = Column(DateTime, server_default=func.now(), onupdate=func.now())
    metadata_ = Column(Text, nullable=True)           # JSON string for extra data


class ConversationTurn(Base):
    """
    One exchange in a session: user said X, bot said Y.
    Stored as text (transcripts from Realtime API).
    """
    __tablename__ = "conversation_turns"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String, ForeignKey("sessions.id"), nullable=False)
    role = Column(String, nullable=False)             # "user" or "assistant"
    content = Column(Text, nullable=False)            # transcript text
    created_at = Column(DateTime, server_default=func.now())
```

### `app/db/database.py`

```python
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from app.core.config import get_settings
from app.db.models import Base

settings = get_settings()

# Create async engine
engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,    # logs SQL in debug mode — very useful during dev
)

# Session factory
AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def init_db():
    """Create all tables on startup. Safe to call multiple times."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_db():
    """FastAPI dependency — yields a DB session per request."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
```

> **💡 Production Thinking:** In production, replace `create_all` with **Alembic migrations**. `create_all` is fine for demos but dangerous in production — it can't handle schema changes. Always think: "How do I change this table 3 months from now without losing data?"

---

## 7. Session Manager

This is your **business logic layer** — it answers: "What does this bot know about this user?"

### `app/services/session_manager.py`

```python
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc
from app.db.models import Session, ConversationTurn
from app.core.logging import logger
import uuid


class SessionManager:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_or_create_session(self, session_id: str | None = None) -> Session:
        """
        If session_id provided and exists → return it (persistent memory).
        Otherwise → create new session.
        """
        if session_id:
            result = await self.db.execute(
                select(Session).where(Session.id == session_id)
            )
            session = result.scalar_one_or_none()
            if session:
                logger.info(f"Resumed session: {session_id}")
                return session

        # Create new session
        new_session = Session(id=str(uuid.uuid4()))
        self.db.add(new_session)
        await self.db.commit()
        await self.db.refresh(new_session)
        logger.info(f"Created new session: {new_session.id}")
        return new_session

    async def get_history(self, session_id: str, limit: int = 10) -> list[ConversationTurn]:
        """
        Fetch last N turns for context injection.
        
        Why limit=10? OpenAI Realtime session has a context window.
        Injecting too much history increases token cost and can confuse the model.
        Start with 10, tune based on your domain.
        """
        result = await self.db.execute(
            select(ConversationTurn)
            .where(ConversationTurn.session_id == session_id)
            .order_by(desc(ConversationTurn.created_at))
            .limit(limit)
        )
        turns = result.scalars().all()
        return list(reversed(turns))  # chronological order

    async def save_turn(self, session_id: str, role: str, content: str):
        """Save one turn (user or assistant) to DB."""
        turn = ConversationTurn(
            session_id=session_id,
            role=role,
            content=content,
        )
        self.db.add(turn)
        await self.db.commit()
        logger.debug(f"Saved turn [{role}] for session {session_id}: {content[:50]}...")

    async def build_history_context(self, session_id: str) -> str:
        """
        Convert stored history into a text block to inject into system prompt.
        This is how we give the Realtime API 'memory'.
        """
        turns = await self.get_history(session_id)
        if not turns:
            return "This is the start of the conversation. No prior history."

        lines = ["Previous conversation history:"]
        for turn in turns:
            prefix = "Customer" if turn.role == "user" else "Agent"
            lines.append(f"{prefix}: {turn.content}")
        
        return "\n".join(lines)
```

> **💡 Key Question This Raises:** "What if the history is very long?"
> Answer: Add a `summary` column to `Session`. When history > 20 turns, call GPT-4o to summarize it into 3-4 sentences and store that. Inject the summary instead of raw turns. This is called **memory compression** — a standard production pattern.

---

## 8. OpenAI Realtime API — Deep Dive

### How It Works (Critical to Understand)

The OpenAI Realtime API is a **WebSocket-based protocol**, not a REST API. You connect once, then exchange JSON **events** bidirectionally.

```
You send events → OpenAI
OpenAI sends events → You
```

### Events You Send to OpenAI

| Event | When | What it does |
|---|---|---|
| `session.update` | On connect | Set voice, instructions, VAD config |
| `input_audio_buffer.append` | Continuously | Stream audio chunks (base64 PCM16) |
| `input_audio_buffer.commit` | Optional | Force end of user turn |
| `response.cancel` | On interruption | Stop current bot response |

### Events OpenAI Sends to You

| Event | Meaning |
|---|---|
| `session.created` | Connected, session is live |
| `input_audio_buffer.speech_started` | VAD detected user is speaking |
| `input_audio_buffer.speech_stopped` | VAD detected user stopped |
| `conversation.item.input_audio_transcription.completed` | User's words as text |
| `response.audio.delta` | Chunk of bot's audio response |
| `response.audio.done` | Bot finished speaking |
| `response.text.delta` | Bot's words as text (for transcript display) |
| `response.done` | Full response cycle complete |
| `error` | Something went wrong |

### Audio Format (This trips everyone up)

OpenAI Realtime API **only** accepts:
- **Format:** PCM16 (raw, uncompressed)
- **Sample rate:** 24000 Hz
- **Channels:** Mono (1 channel)
- **Encoding:** Base64 when sent as JSON

Your frontend must encode mic audio to this exact format before sending. This is the most common source of "no response" bugs.

> **💡 Debug Tip:** If you send audio and get no `speech_started` event back, the audio format is wrong. Log the first few bytes and verify sample rate.

---

## 9. WebSocket Bridge — The Heart of the App

### `app/services/realtime_bridge.py`

```python
import asyncio
import json
import base64
import websockets
from app.core.config import get_settings
from app.core.logging import logger

settings = get_settings()

REALTIME_URL = f"wss://api.openai.com/v1/realtime?model={settings.openai_realtime_model}"


class RealtimeBridge:
    """
    Manages the WebSocket connection to OpenAI Realtime API.
    
    Think of this as a "client" that wraps the OpenAI WS protocol.
    One instance per user session.
    """

    def __init__(self, session_id: str, system_prompt: str):
        self.session_id = session_id
        self.system_prompt = system_prompt
        self.openai_ws = None
        self._connected = False

    async def connect(self):
        """Open WebSocket to OpenAI Realtime API."""
        headers = {
            "Authorization": f"Bearer {settings.openai_api_key}",
            "OpenAI-Beta": "realtime=v1",
        }
        self.openai_ws = await websockets.connect(REALTIME_URL, extra_headers=headers)
        self._connected = True
        logger.info(f"[{self.session_id}] Connected to OpenAI Realtime API")

        # Configure the session immediately after connecting
        await self._configure_session()

    async def _configure_session(self):
        """
        Send session.update to set up voice, instructions, VAD.
        This is called ONCE right after connecting.
        """
        event = {
            "type": "session.update",
            "session": {
                "modalities": ["audio", "text"],
                "instructions": self.system_prompt,
                "voice": settings.voice,
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_transcription": {
                    "model": "whisper-1"   # enables transcript events
                },
                "turn_detection": {
                    "type": "server_vad",       # OpenAI handles silence detection
                    "threshold": 0.5,           # 0.0–1.0, higher = less sensitive
                    "prefix_padding_ms": 300,   # audio before speech is detected
                    "silence_duration_ms": 600, # how long silence before turn ends
                },
                "temperature": 0.7,
            }
        }
        await self.openai_ws.send(json.dumps(event))
        logger.debug(f"[{self.session_id}] Session configured")

    async def send_audio(self, audio_bytes: bytes):
        """
        Forward a raw audio chunk from the browser to OpenAI.
        Audio must be PCM16, 24kHz, mono.
        """
        if not self._connected:
            return
        
        audio_b64 = base64.b64encode(audio_bytes).decode("utf-8")
        event = {
            "type": "input_audio_buffer.append",
            "audio": audio_b64,
        }
        await self.openai_ws.send(json.dumps(event))

    async def cancel_response(self):
        """
        Call this when user starts speaking while bot is talking.
        Interruption handling — makes conversation feel natural.
        """
        event = {"type": "response.cancel"}
        await self.openai_ws.send(json.dumps(event))
        logger.debug(f"[{self.session_id}] Response cancelled (interruption)")

    async def receive_events(self):
        """
        Async generator — yields events from OpenAI as they arrive.
        Use this in the WS handler with `async for event in bridge.receive_events()`.
        """
        async for raw_message in self.openai_ws:
            try:
                event = json.loads(raw_message)
                yield event
            except json.JSONDecodeError:
                logger.error(f"[{self.session_id}] Failed to parse OpenAI event")

    async def disconnect(self):
        if self.openai_ws and self._connected:
            await self.openai_ws.close()
            self._connected = False
            logger.info(f"[{self.session_id}] Disconnected from OpenAI Realtime API")
```

### `app/api/v1/websocket.py`

```python
import asyncio
import json
import base64
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from app.db.database import get_db
from app.services.session_manager import SessionManager
from app.services.realtime_bridge import RealtimeBridge
from app.core.config import get_settings
from app.core.logging import logger

router = APIRouter()
settings = get_settings()


def build_system_prompt(history_context: str) -> str:
    """
    The system prompt is your bot's identity, rules, and memory.
    This is THE most important thing to get right for a customer support bot.
    """
    return f"""You are {settings.bot_name}, a friendly and professional customer support agent for {settings.company_name}.

## Your Personality
- Warm, helpful, and patient
- Speak naturally — this is a voice conversation, not a chat
- You understand both Hindi and English. Respond in whichever language the customer uses.
- If they speak Hinglish (mix of Hindi and English), match their style naturally
- Keep responses concise — no one likes long speeches on a call

## Your Rules
- Only answer questions related to {settings.company_name}'s products and services
- If you don't know something, say so honestly and offer to connect them with a human agent
- Never make up information — better to say "I'll check on that" than to guess
- Do not discuss competitors

## Conversation History
{history_context}

## Important
- You are speaking — not typing. Avoid bullet points, lists, or markdown.
- Use natural speech patterns: "Sure!", "Of course!", "Let me check that for you."
- If the customer seems frustrated, acknowledge it before solving the problem.
"""


@router.websocket("/ws/voice/{session_id}")
async def voice_websocket(
    websocket: WebSocket,
    session_id: str,
    db: AsyncSession = Depends(get_db),
):
    await websocket.accept()
    logger.info(f"Browser connected: session_id={session_id}")

    # --- Setup ---
    session_mgr = SessionManager(db)
    session = await session_mgr.get_or_create_session(session_id)
    history_context = await session_mgr.build_history_context(session.id)
    system_prompt = build_system_prompt(history_context)

    bridge = RealtimeBridge(session_id=session.id, system_prompt=system_prompt)

    # Buffers to capture transcripts for saving to DB
    current_user_transcript = ""
    current_bot_transcript = ""

    try:
        await bridge.connect()

        # Run two concurrent tasks:
        # 1. browser_to_openai — read audio from browser, forward to OpenAI
        # 2. openai_to_browser — read events from OpenAI, forward audio to browser

        async def browser_to_openai():
            """Read audio chunks from browser WebSocket, forward to OpenAI."""
            nonlocal current_user_transcript
            try:
                while True:
                    data = await websocket.receive()

                    if "bytes" in data:
                        # Raw audio bytes from browser
                        await bridge.send_audio(data["bytes"])

                    elif "text" in data:
                        # Control messages from browser (JSON)
                        msg = json.loads(data["text"])
                        
                        if msg.get("type") == "interrupt":
                            # User started talking while bot was speaking
                            await bridge.cancel_response()
                        
                        elif msg.get("type") == "ping":
                            await websocket.send_text(json.dumps({"type": "pong"}))

            except WebSocketDisconnect:
                logger.info(f"[{session.id}] Browser disconnected")

        async def openai_to_browser():
            """Read events from OpenAI, forward relevant data to browser."""
            nonlocal current_user_transcript, current_bot_transcript

            async for event in bridge.receive_events():
                event_type = event.get("type", "")

                # --- Audio response chunk → send to browser ---
                if event_type == "response.audio.delta":
                    audio_b64 = event.get("delta", "")
                    if audio_b64:
                        audio_bytes = base64.b64decode(audio_b64)
                        await websocket.send_bytes(audio_bytes)

                # --- User transcript available ---
                elif event_type == "conversation.item.input_audio_transcription.completed":
                    transcript = event.get("transcript", "")
                    current_user_transcript = transcript
                    logger.info(f"[{session.id}] User said: {transcript}")
                    # Send transcript to browser for display
                    await websocket.send_text(json.dumps({
                        "type": "user_transcript",
                        "text": transcript,
                    }))

                # --- Bot text streaming (for display) ---
                elif event_type == "response.text.delta":
                    delta = event.get("delta", "")
                    current_bot_transcript += delta
                    await websocket.send_text(json.dumps({
                        "type": "bot_transcript_delta",
                        "text": delta,
                    }))

                # --- Bot finished speaking ---
                elif event_type == "response.done":
                    logger.info(f"[{session.id}] Bot response complete")
                    # Save this exchange to DB
                    if current_user_transcript:
                        await session_mgr.save_turn(session.id, "user", current_user_transcript)
                    if current_bot_transcript:
                        await session_mgr.save_turn(session.id, "assistant", current_bot_transcript)
                    # Reset buffers
                    current_user_transcript = ""
                    current_bot_transcript = ""
                    # Signal to browser that response is complete
                    await websocket.send_text(json.dumps({"type": "response_done"}))

                # --- VAD events (useful for UI feedback) ---
                elif event_type == "input_audio_buffer.speech_started":
                    await websocket.send_text(json.dumps({"type": "speech_started"}))

                elif event_type == "input_audio_buffer.speech_stopped":
                    await websocket.send_text(json.dumps({"type": "speech_stopped"}))

                # --- Error handling ---
                elif event_type == "error":
                    error_msg = event.get("error", {}).get("message", "Unknown error")
                    logger.error(f"[{session.id}] OpenAI error: {error_msg}")
                    await websocket.send_text(json.dumps({
                        "type": "error",
                        "message": error_msg,
                    }))

        # Run both tasks concurrently
        await asyncio.gather(
            browser_to_openai(),
            openai_to_browser(),
            return_exceptions=True,
        )

    except Exception as e:
        logger.error(f"[{session.id}] Bridge error: {e}", exc_info=True)
    finally:
        await bridge.disconnect()
        logger.info(f"[{session.id}] Session cleanup done")
```

> **💡 Key Design Decision — `asyncio.gather`:**  
> We run two coroutines concurrently. If one dies (e.g. browser disconnects), `return_exceptions=True` prevents it from crashing the other. Then the `finally` block always cleans up the OpenAI connection. Always clean up WebSocket connections — leaked connections cost money.

---

## 10. System Prompt — Customer Support Persona

The system prompt is where **your business logic lives**. For a customer support bot, think through:

### Questions to Ask Before Writing the Prompt

1. **What CAN the bot answer?** — List your FAQs / knowledge base topics
2. **What CANNOT the bot answer?** — Escalation triggers (refund > X amount, legal issues, etc.)
3. **What is the escalation path?** — "I'll connect you to a human agent" → but where does that go?
4. **What tone?** — Formal? Casual? Industry-specific language?
5. **What data does it have access to?** — For this demo: none (FAQ only). In production: customer DB lookup via function calling.

### For Hinglish Support — Prompt Tips

```
GOOD: "Respond in the same language the customer uses. 
       If they mix Hindi and English, match their natural style."

BAD: "Always respond in Hindi." ← too rigid
BAD: "Translate everything to English." ← feels robotic
```

> **💡 Production Thinking:** In production, the system prompt would include a "knowledge base" section with your actual FAQ content. You'd fetch relevant FAQs using RAG (Retrieval Augmented Generation) based on what the user said, and inject the top 3-5 into the prompt dynamically. For demo, just hardcode a few FAQs.

---

## 11. API Routes

### `app/api/v1/sessions.py`

```python
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.db.database import get_db
from app.db.models import Session, ConversationTurn

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.get("/")
async def list_sessions(db: AsyncSession = Depends(get_db)):
    """List all sessions — useful during demo to show persistent memory."""
    result = await db.execute(select(Session).order_by(Session.created_at.desc()))
    sessions = result.scalars().all()
    return [{"id": s.id, "created_at": s.created_at, "last_active": s.last_active} 
            for s in sessions]


@router.get("/{session_id}/history")
async def get_session_history(session_id: str, db: AsyncSession = Depends(get_db)):
    """Get full conversation history for a session."""
    result = await db.execute(
        select(ConversationTurn)
        .where(ConversationTurn.session_id == session_id)
        .order_by(ConversationTurn.created_at)
    )
    turns = result.scalars().all()
    return [{"role": t.role, "content": t.content, "created_at": t.created_at} 
            for t in turns]


@router.delete("/{session_id}")
async def delete_session(session_id: str, db: AsyncSession = Depends(get_db)):
    """Delete a session and its history."""
    # Delete turns first (foreign key), then session
    from sqlalchemy import delete
    await db.execute(delete(ConversationTurn).where(ConversationTurn.session_id == session_id))
    await db.execute(delete(Session).where(Session.id == session_id))
    await db.commit()
    return {"message": f"Session {session_id} deleted"}
```

---

## 12. `main.py` — Wiring Everything Together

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
from app.api.v1.sessions import router as sessions_router

settings = get_settings()
setup_logging(debug=settings.debug)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown logic."""
    # Startup
    logger.info("Starting Voicebot server...")
    await init_db()
    logger.info("Database initialized")
    yield
    # Shutdown
    logger.info("Shutting down Voicebot server...")


app = FastAPI(
    title="S2S Voicebot",
    description="Customer Support Voice Agent using OpenAI Realtime API",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS — allow browser to connect from same machine
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # tighten this in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Routes
app.include_router(ws_router, tags=["websocket"])
app.include_router(sessions_router, prefix="/api/v1")

# Serve frontend static files
if os.path.exists("frontend"):
    app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")


@app.get("/health")
async def health():
    return {"status": "ok", "model": settings.openai_realtime_model}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=settings.debug,
        log_level="debug" if settings.debug else "info",
    )
```

---

## 13. Build Order — What to Code First

This is the most important section for avoiding frustration. Build in this exact order:

```
Phase 1 — Foundation (no audio yet)
├── 1. core/config.py             ← Settings work
├── 2. core/logging.py            ← Can see what's happening
├── 3. db/models.py               ← Tables defined
├── 4. db/database.py             ← DB connects
├── 5. main.py (skeleton)         ← Server starts, /health works
└── ✅ TEST: `uvicorn main:app` → visit http://localhost:8000/health

Phase 2 — Memory Layer
├── 6. services/session_manager.py
├── 7. api/v1/sessions.py
└── ✅ TEST: POST /api/v1/sessions, GET /api/v1/sessions → see DB working

Phase 3 — OpenAI Bridge (no browser yet)
├── 8. services/realtime_bridge.py
└── ✅ TEST: Write a small test script that connects to OpenAI,
           sends a pre-recorded WAV file, and prints the transcript

Phase 4 — WebSocket Endpoint
├── 9. api/v1/websocket.py
└── ✅ TEST: Use a WebSocket test tool (like websocat or Postman)
           to connect and send audio bytes

Phase 5 — Frontend (AI-generated)
└── 10. frontend/ folder → generate with AI, point at ws://localhost:8000/ws/voice/
```

> **💡 Why this order?** Each phase is testable independently. You NEVER want to debug audio issues, database issues, AND WebSocket issues at the same time. Isolate each layer.

---

## 14. Testing Without a Frontend

### Test 1 — Verify DB works

```python
# tests/test_session_manager.py
import asyncio
from app.db.database import init_db, AsyncSessionLocal
from app.services.session_manager import SessionManager

async def test():
    await init_db()
    async with AsyncSessionLocal() as db:
        mgr = SessionManager(db)
        session = await mgr.get_or_create_session()
        print(f"Session created: {session.id}")
        
        await mgr.save_turn(session.id, "user", "Hello, I need help")
        await mgr.save_turn(session.id, "assistant", "Sure, how can I help you?")
        
        context = await mgr.build_history_context(session.id)
        print(context)

asyncio.run(test())
```

### Test 2 — Verify OpenAI Realtime Connection

```python
# tests/test_bridge.py
import asyncio
from app.services.realtime_bridge import RealtimeBridge

async def test():
    bridge = RealtimeBridge(
        session_id="test-123",
        system_prompt="You are a helpful assistant."
    )
    await bridge.connect()
    print("Connected!")
    
    # Listen for 5 seconds to see session.created event
    async for event in bridge.receive_events():
        print(f"Event: {event.get('type')}")
        if event.get("type") == "session.created":
            print("Session created successfully!")
            break
    
    await bridge.disconnect()

asyncio.run(test())
```

### Test 3 — WebSocket with `websocat`

```bash
# Install websocat
# Then connect to your WS endpoint
websocat ws://localhost:8000/ws/voice/test-session-001
```

---

## 15. Common Problems & How to Think Through Them

### Problem 1: "I send audio but get no response"

**How to think:**
1. Is the WebSocket to OpenAI even connecting? → Check logs for "Connected to OpenAI Realtime API"
2. Is audio being forwarded? → Add a log inside `send_audio()`
3. Is the audio format correct? → PCM16, 24kHz, mono?
4. Is VAD triggering? → Are you seeing `speech_started` events?
5. Is the session configured? → Did `session.update` succeed?

Work through the chain, one step at a time.

### Problem 2: "Bot responds in English even when user speaks Hindi"

**How to think:**
- The Realtime model defaults to English
- Your system prompt language instruction may not be strong enough
- Add to system prompt: "You MUST respond in the same language as the user's last message."
- Whisper (the STT inside Realtime) handles Hindi well, but you need to confirm transcript encoding

### Problem 3: "WebSocket disconnects randomly"

**How to think:**
- Network timeouts — add a ping/pong keepalive loop
- OpenAI session has a max duration (currently 30 min) — handle `session.expired` event
- Your server might be crashing silently — check logs

Keepalive pattern:
```python
async def keepalive():
    while True:
        await asyncio.sleep(20)
        await websocket.send_text(json.dumps({"type": "ping"}))
```

### Problem 4: "Bot interrupts itself / double-speaks"

**How to think:**
- You likely have two concurrent response cycles running
- Ensure `response.cancel` is sent when `speech_started` is received
- Check that you're not accidentally triggering a new response before the previous one ends

### Problem 5: "Memory not working — bot doesn't remember previous sessions"

**How to think:**
- Is the same `session_id` being passed from the browser on reconnect?
- Is the history actually being saved? → Check DB with `GET /api/v1/sessions/{id}/history`
- Is history being injected into the system prompt? → Log `build_history_context()` output

### Problem 6: "High latency — feels slow"

**How to think:**
- Realtime API itself: ~300-500ms is normal
- Your server adding latency? → Are you doing anything async-blocking?
- Are you waiting for full audio before sending? → Must stream chunks in real-time
- Network latency on localhost should be negligible

---

## 16. Production Upgrade Path (Tips)

These are the questions that WILL come up when you take this to production. Think about them now even if you don't implement them yet.

| Concern | Demo Approach | Production Approach |
|---|---|---|
| Database | SQLite single file | PostgreSQL + connection pooling |
| Migrations | `create_all()` | Alembic versioned migrations |
| Secrets | `.env` file | AWS Secrets Manager / Azure Key Vault |
| Concurrency | Single user | Redis for session state, horizontal scaling |
| Auth | None | JWT tokens, validate on WS connect |
| Rate limiting | None | Per-user token bucket (slowapi) |
| Logging | stdout | Structured JSON → ELK / Datadog |
| Cost control | None | Per-session token tracking, budget alerts |
| Knowledge base | Hardcoded in prompt | Vector DB (Pinecone/Weaviate) + RAG |
| Escalation | Just say "contact support" | Live agent handoff (e.g. Twilio, LiveKit) |
| Monitoring | None | Latency metrics, error rates, session heatmaps |
| HTTPS/WSS | HTTP localhost | SSL termination at reverse proxy (nginx/Caddy) |

> **The most important production question:** "What happens when OpenAI is down?"  
> Answer: Implement a circuit breaker — if OpenAI fails 3 times in a row, stop trying for 60 seconds and return a graceful fallback message to the user. Never let your service go down just because a third-party API has an outage.

---

## Quick Start Checklist

```
□ Clone repo, activate .venv
□ Copy .env.example → .env, fill OPENAI_API_KEY
□ uv add [dependencies]
□ Create app/db/ folder and files
□ Create app/services/session_manager.py
□ Create app/services/realtime_bridge.py
□ Create app/api/v1/websocket.py
□ Create app/api/v1/sessions.py
□ Update main.py
□ Run: python main.py
□ Test: GET http://localhost:8000/health → {"status": "ok"}
□ Test: python tests/test_session_manager.py
□ Test: python tests/test_bridge.py
□ Build frontend with AI (next phase)
□ End-to-end voice test
```

---

*Guide version 1.0 | Stack: OpenAI Realtime API + FastAPI + SQLite | Demo build*